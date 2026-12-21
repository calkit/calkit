"""Change sets: sets of changes to a project by one person, like pull
requests, made in the hub's editor so far, in answer to a request or not.

Each one's saves are commits on a branch of its own, submitted as a pull
request for the project's writers to review, or, for someone who can edit,
if they'd rather, commits straight to the default branch. Comments count,
since they're in the project's files. Where it goes, and whose token makes
it, depends on who's making it and what they're answering:

- A writer pushes to the project's repo with their own token.
- Someone answering a request has the hub's GitHub App push to the
  project's repo, which needs no GitHub account of theirs, but runs their
  changes in the project's CI once submitted, unless the request is for
  GitHub users, whose suggestions go in their fork.
- Someone suggesting unasked does so in a fork of the project's repo in
  their own GitHub account, made with their token, so the project's CI
  treats it as any outsider's pull request, without its secrets, and it
  makes an inbound request for the project's writers to see.

Someone with a link anyone can answer needn't sign in: their change set is
theirs by a secret their browser keeps.
"""

import base64
import logging
import posixpath
import re
import secrets
import time
import uuid
from datetime import datetime
from typing import Any, Literal
from urllib.parse import quote

import git
import requests
from fastapi import APIRouter, Header, HTTPException
from git.exc import GitCommandError
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from sqlmodel import Session, col, func, or_, select

import app.projects
from app import github, users
from app.api.deps import CurrentUser, CurrentUserOptional, SessionDep
from app.api.routes.projects.collab_requests import (
    can_write,
    check_request,
    complete_request,
    get_n_uses,
    get_request_by_token,
    has_recipient,
    is_open,
)
from app.api.routes.projects.core import (
    _github_token_for_repo,
    _normalize_artifact_file_path,
)
from app.core import utcnow
from app.git import (
    _FETCHED_REF_NS,
    GIT_FETCH_TIMEOUT,
    expire_shared_read_clone,
    get_default_branch,
    get_repo,
)
from app.models import (
    Account,
    ChangeSet,
    CollabRequest,
    CommentHighlight,
    Project,
    User,
    UserOrgMembership,
    UserProjectAccess,
)
from app.models.core import ROLE_IDS
from app.security import hash_refresh_token

logger = logging.getLogger(__name__)

router = APIRouter()

GITHUB_API = "https://api.github.com"

SecretHeader = Header(default=None, alias="X-Change-Set-Secret")

# When each change set's pull request was last checked on GitHub, so pages
# listing them don't ask on every load
STATUS_TTL_SECONDS = 60
_STATUS_CHECKED: dict[uuid.UUID, float] = {}


class ChangeSetPublic(BaseModel):
    id: uuid.UUID
    number: int
    title: str | None = None
    doc_path: str | None = None
    direct: bool = False
    status: Literal["open", "submitted", "merged", "closed"]
    user_id: uuid.UUID | None = None
    # Who made it: their Calkit account name, or else the name they gave
    author: str
    account_name: str | None = None
    request_id: uuid.UUID | None = None
    branch: str
    # The editor's fork it's in, or None when it's in the project's repo
    fork: str | None = None
    pr_number: int | None = None
    pr_url: str | None = None
    n_commits: int = 0
    archived: datetime | None = None
    created: datetime
    updated: datetime


class ChangeSetState(ChangeSetPublic):
    # Whether its branch exists, once something's saved
    exists: bool = False
    # What the editor builds on: its head, or, before anything's saved, the
    # default branch's
    head_sha: str | None = None
    default_branch: str | None = None
    # Commits on the default branch it doesn't have
    behind: int = 0
    # Why saving isn't possible, if it isn't
    problem: str | None = None


class ChangeSetCreated(ChangeSetPublic):
    # For someone not signed in, what makes it theirs, shown only now
    secret: str | None = None


class ChangeSetPost(BaseModel):
    doc_path: str | None = Field(default=None, max_length=1024)
    title: str | None = Field(default=None, max_length=255)
    # The request it answers, by its link's token, or, for one sent to the
    # user, its ID
    request_token: str | None = Field(default=None, max_length=255)
    request_id: uuid.UUID | None = None
    # Straight to the default branch, for someone who can edit it
    direct: bool = False
    # For someone not signed in, for its commits
    author_name: str | None = Field(default=None, max_length=255)
    author_email: EmailStr | None = None


class ChangeSetComment(BaseModel):
    """A comment the hub writes into a file, for someone asked only to
    comment, so nothing else they send reaches it: a new thread, or a reply
    to or resolving one of the file's by its ID.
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


class ChangeSetFile(BaseModel):
    path: str
    # Its text, or, asked only to comment, the comment
    text: str | None = None
    comment: ChangeSetComment | None = None
    message: str | None = None
    # The head the text was edited on, so others' saves aren't replaced
    base: str


class ChangeSetPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    archived: bool | None = None


class ChangeSetSubmission(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    # A note to the project's writers
    body: str | None = None


def _call_github(
    method: str, path: str, token: str, **kwargs: Any
) -> requests.Response:
    try:
        return requests.request(
            method,
            f"{GITHUB_API}{path}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=20,
            **kwargs,
        )
    except requests.RequestException as e:
        raise HTTPException(502, f"Couldn't reach GitHub: {e}")


def _get_app_token(upstream: str) -> str:
    owner, name = upstream.split("/", 1)
    try:
        # Only what change sets need, so nothing else can be done with it
        return github.get_app_installation_token(
            owner,
            name,
            permissions={"contents": "write", "pull_requests": "write"},
        )
    except github.GitHubAppNotConfigured:
        raise HTTPException(409, "Saving isn't set up on this hub")
    except HTTPException as e:
        if "returned 404" in str(e.detail):
            raise HTTPException(
                409, f"Calkit's GitHub App isn't installed on {upstream}"
            )
        raise HTTPException(
            409, f"Calkit's GitHub App can't write pull requests to {upstream}"
        )


def _get_user_token(session: Session, user: User | None) -> str:
    if user is None:
        raise HTTPException(409, "Sign in to save")
    if not user.github_username:
        raise HTTPException(409, "GitHub account needed to save")
    try:
        return users.get_github_token(session=session, user=user)
    except HTTPException:
        raise HTTPException(409, "Reconnect GitHub to save")


def _get_target(
    session: Session,
    project: Project,
    user: User | None,
    request: CollabRequest | None,
    path: str | None = None,
) -> tuple[str, str, bool]:
    """The token to save a change set with, the account it's saved in, and
    whether that's a fork, or a 409 saying why it can't be saved, e.g., to
    a path in the project.

    A request is checked on every use, so cancelling one stops its change
    sets saving.
    """
    upstream = str(project.github_repo)
    owner = upstream.split("/")[0]
    # Only one sent out grants anything, and only adds to what a writer has
    grant = request if request and request.direction == "outbound" else None
    if can_write(project):
        assert user is not None
        token = _github_token_for_repo(
            session,
            user,
            upstream,
            permissions={"contents": "write", "pull_requests": "write"},
        )
        if token is None:
            raise HTTPException(409, "Reconnect GitHub to save")
        return token, owner, False
    if grant is not None:
        check_request(session, grant, user, path, sign_in_later=True)
        if grant.identity != "github" or grant.action == "edit":
            return _get_app_token(upstream), owner, False
    token = _get_user_token(session, user)
    return token, str(user.github_username) if user else "", True


def _fetch_from_fork(repo: git.Repo, fork: str, branch: str, sha: str) -> None:
    """Put a fork's change set head in the hub's clone, so the editor can
    load it, where loading a ref looks for one fetched on demand.
    """
    try:
        repo.commit(sha)
        return
    except ValueError:
        pass
    try:
        repo.git.fetch(
            [
                f"https://github.com/{fork}.git",
                f"+refs/heads/{branch}:{_FETCHED_REF_NS}/{sha}",
            ],
            kill_after_timeout=GIT_FETCH_TIMEOUT,
        )
    except GitCommandError as e:
        logger.warning(f"Couldn't fetch {branch} from {fork}: {e}")


def _to_public(project: Project, record: ChangeSet) -> ChangeSetPublic:
    upstream = project.github_repo
    account_name = record.user.account.name if record.user else None
    return ChangeSetPublic(
        id=record.id,
        number=record.number,
        title=record.title,
        doc_path=record.doc_path,
        direct=record.direct,
        status=record.status,
        user_id=record.user_id,
        author=account_name or record.author_name or "Anonymous",
        account_name=account_name,
        request_id=record.request_id,
        branch=record.branch,
        fork=record.repo if record.repo and record.repo != upstream else None,
        pr_number=record.pr_number,
        pr_url=(
            f"https://github.com/{upstream}/pull/{record.pr_number}"
            if record.pr_number
            else None
        ),
        n_commits=len(record.commit_shas),
        archived=record.archived,
        created=record.created,
        updated=record.updated,
    )


def _refresh_status(
    session: Session,
    project: Project,
    user: User | None,
    record: ChangeSet,
) -> None:
    """Catch a submitted change set up with its pull request, merged,
    closed, or reopened on GitHub.
    """

    # Merged, i.e., accepted, or closed, it's done, as is the request it
    # answers once merged, until reopened
    def finish() -> None:
        record.archived = utcnow()
        if record.status == "merged":
            complete_request(
                session,
                record.request,
                record.user_id,
                record.author_email,
                accepted=True,
            )

    # E.g., one merged before being finished was
    if record.status in ("merged", "closed") and record.archived is None:
        finish()
        session.add(record)
        session.commit()
        session.refresh(record)
    # Closed ones too, since a pull request can be reopened, but not one
    # checked lately
    if record.status not in ("submitted", "closed") or not record.pr_number:
        return
    now = time.monotonic()
    if now - _STATUS_CHECKED.get(record.id, -1e9) < STATUS_TTL_SECONDS:
        return
    _STATUS_CHECKED[record.id] = now
    upstream = str(project.github_repo)
    try:
        token = (
            _github_token_for_repo(session, user, upstream)
            if user
            else _get_app_token(upstream)
        )
        if token is None:
            return
        resp = _call_github(
            "GET", f"/repos/{upstream}/pulls/{record.pr_number}", token
        )
    except HTTPException:
        return
    if not resp.ok:
        return
    pull = resp.json()
    status: Literal["submitted", "merged", "closed"]
    if pull.get("merged"):
        status = "merged"
    elif pull.get("state") == "closed":
        status = "closed"
    else:
        status = "submitted"
    if status == record.status:
        return
    record.status = status
    if status in ("merged", "closed") and record.archived is None:
        finish()
    elif status == "submitted":
        record.archived = None
    session.add(record)
    session.commit()
    session.refresh(record)


def _get_project(
    owner_name: str, project_name: str, session: Session, user: User | None
) -> Project:
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=user,
        min_access_level="read",
    )
    if not project.github_repo:
        raise HTTPException(409, "Project has no GitHub repo")
    return project


def _get_record(
    session: Session,
    project: Project,
    user: User | None,
    change_set_id: uuid.UUID,
    secret: str | None,
) -> ChangeSet:
    """A change set of the user's, or, for one made by someone not signed
    in, of whoever has its secret.
    """
    record = session.get(ChangeSet, change_set_id)
    if record is None or record.project_id != project.id:
        raise HTTPException(404, "Suggestion not found")
    if user is not None and record.user_id == user.id:
        return record
    if (
        record.user_id is None
        and record.secret_hash
        and secret
        and secrets.compare_digest(
            hash_refresh_token(secret), record.secret_hash
        )
    ):
        return record
    raise HTTPException(404, "Suggestion not found")


def _get_state(
    session: Session,
    project: Project,
    user: User | None,
    record: ChangeSet,
    repo: git.Repo,
) -> tuple[ChangeSetState, str | None]:
    """The change set as it stands on GitHub, and the token to change it
    with, if it can be.
    """
    _refresh_status(session, project, user, record)
    upstream = str(project.github_repo)
    default = get_default_branch(repo)
    try:
        out = str(repo.git.ls_remote(["origin", f"refs/heads/{default}"]))
    except GitCommandError:
        out = ""
    state = ChangeSetState(
        **_to_public(project, record).model_dump(),
        default_branch=default,
        head_sha=out.split()[0] if out.strip() else None,
    )
    token: str | None = None
    try:
        token, account, _ = _get_target(
            session, project, user, record.request, record.doc_path
        )
        # Where it's saved can't change, e.g., if a writer is a writer no
        # longer
        if record.repo is not None and record.repo.split("/")[0] != account:
            raise HTTPException(409, "Can't save here any more")
        if record.direct and not _can_save_directly(project, record.request):
            raise HTTPException(409, "Can't edit directly any more")
    except HTTPException as e:
        state.problem = str(e.detail)
    if record.status in ("merged", "closed"):
        state.problem = f"Change set {record.status}"
    # Straight to the default branch, which is its head
    if record.direct:
        state.exists = True
        return state, None if state.problem else token
    if record.repo is None or token is None:
        return state, None if state.problem else token
    ref = _call_github(
        "GET", f"/repos/{record.repo}/git/ref/heads/{record.branch}", token
    )
    if ref.ok:
        state.exists = True
        state.head_sha = ref.json()["object"]["sha"]
        head = f"{record.repo.split('/')[0]}:{record.branch}"
        compare = _call_github(
            "GET", f"/repos/{upstream}/compare/{default}...{head}", token
        )
        if compare.ok:
            state.behind = int(compare.json().get("behind_by") or 0)
            # The branch is the record of its commits, which can come from
            # elsewhere, e.g., a maintainer's push to its pull request, unless
            # they're all in the default branch now, or too many to list
            commit_shas = [
                str(c["sha"]) for c in compare.json().get("commits") or []
            ]
            n_total = int(compare.json().get("total_commits") or 0)
            if (
                record.status in ("open", "submitted")
                and commit_shas
                and len(commit_shas) == n_total
                and commit_shas != record.commit_shas
            ):
                record.commit_shas = commit_shas
                session.add(record)
                session.commit()
                session.refresh(record)
                state.n_commits = len(commit_shas)
        if record.repo != upstream and state.head_sha:
            _fetch_from_fork(repo, record.repo, record.branch, state.head_sha)
    return state, None if state.problem else token


def _can_save_directly(
    project: Project, request: CollabRequest | None
) -> bool:
    """Whether a change set can go straight to the default branch: for a
    writer, or someone answering a request to edit.
    """
    return can_write(project) or (
        request is not None
        and request.direction == "outbound"
        and request.action == "edit"
    )


def add_comment_to_text(
    path: str, text: str, comment: ChangeSetComment, author: str
) -> str:
    """A file's text with a comment written into it as Calkit writes
    comments, which escapes what would run, e.g., inline code, or a 409
    saying why it can't be.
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
            fm = re.match(
                r"---[ \t]*\n(?:.*?\n)?---[ \t]*(?:\n|$)", text, re.S
            )
            first = fm.group().rstrip("\n").count("\n") + 2 if fm else 1
            thread = calkit.quarto.QuartoComment(
                entries=[entry],
                highlight=comment.highlight or None,
                id=calkit.quarto.new_comment_id(),
            )
            return str(
                calkit.quarto.add_comment(
                    text,
                    max(comment.line or first, first),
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
            id=calkit.latex.new_comment_id(),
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


def _place_on_pdf(
    session: Session,
    owner_name: str,
    project_name: str,
    user: User | None,
    path: str,
    text: str,
    comment: ChangeSetComment,
) -> ChangeSetComment:
    """A comment on text selected in a PDF, placed in its source paragraph
    as it is in the change set, where it goes, or a 409."""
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


def get_suggester(user: User | None, record: ChangeSet) -> str:
    """Who suggested a change set, for its commits and PR, which anyone can
    claim to be without signing in, so those names are marked.
    """
    if user is not None:
        account = user.account.name
        return f"{user.full_name} (@{account})" if user.full_name else account
    return f"{record.author_name or 'Someone with link'} (not signed in)"


def _complete(session: Session, record: ChangeSet, user: User | None) -> None:
    """Mark the request a change set answers completed, if it was for
    someone, rather than anyone with its link, whose is completed once the
    change set's accepted.
    """
    complete_request(
        session,
        record.request,
        user.id if user else None,
        None
        if user
        else record.author_email
        or (record.request.recipient_email if record.request else None),
    )


def _import_pull_requests(
    session: Session, project: Project, user: User
) -> None:
    """Record the project's open pull requests made elsewhere, e.g., on
    GitHub or by pushing a branch, as change sets, so all its suggestions
    are listed together, its writers' own included.
    """
    upstream = project.github_repo
    if not upstream:
        return
    try:
        token = _github_token_for_repo(session, user, upstream)
        if token is None:
            return
        resp = _call_github(
            "GET",
            f"/repos/{upstream}/pulls",
            token,
            params={"state": "open", "per_page": 100},
        )
    except HTTPException:
        return
    if not resp.ok or not isinstance(resp.json(), list):
        return
    known = set(
        session.exec(
            select(ChangeSet.pr_number).where(
                ChangeSet.project_id == project.id,
                col(ChangeSet.pr_number).is_not(None),
            )
        ).all()
    )
    for pr in resp.json():
        if pr["number"] in known:
            continue
        login = (pr.get("user") or {}).get("login") or ""
        author = (
            users.get_user_by_github_username(
                session=session, github_username=login
            )
            if login
            else None
        )
        head_repo = ((pr.get("head") or {}).get("repo") or {}).get("full_name")
        number = (
            session.exec(
                select(func.max(ChangeSet.number)).where(
                    ChangeSet.project_id == project.id
                )
            ).one()
            or 0
        ) + 1
        session.add(
            ChangeSet(
                project_id=project.id,
                user_id=author.id if author else None,
                author_name=None if author else login or None,
                number=number,
                title=str(pr.get("title") or "")[:255] or None,
                branch=str((pr.get("head") or {}).get("ref") or "")[:255],
                repo=head_repo
                if head_repo and head_repo != upstream
                else None,
                pr_number=pr["number"],
                status="submitted",
            )
        )
        try:
            session.commit()
        except IntegrityError:
            # Numbered by another listing at once; it's found next time
            session.rollback()


@router.get("/projects/{owner_name}/{project_name}/change-sets")
def get_project_change_sets(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUser,
    everyone: bool = False,
    archived: bool = False,
    request_id: uuid.UUID | None = None,
) -> list[ChangeSetPublic]:
    """The user's change sets on a project, or, for those who can write to
    it, everyone's, either still going or archived, latest first, e.g.,
    those answering a request.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    query = select(ChangeSet).where(ChangeSet.project_id == project.id)
    if everyone:
        if not can_write(project):
            raise HTTPException(403, "Only writers see everyone's")
        if not archived and request_id is None:
            _import_pull_requests(session, project, current_user)
    else:
        query = query.where(ChangeSet.user_id == current_user.id)
    if request_id is not None:
        query = query.where(ChangeSet.request_id == request_id)
    elif archived:
        query = query.where(col(ChangeSet.archived).is_not(None))
    else:
        query = query.where(col(ChangeSet.archived).is_(None))
    records = session.exec(
        query.options(
            selectinload(ChangeSet.user).selectinload(  # type: ignore[arg-type]
                User.account  # type: ignore[arg-type]
            )
        )
        .order_by(col(ChangeSet.updated).desc())
        .limit(200)
    ).all()
    for record in records:
        _refresh_status(session, project, current_user, record)
    # Leaving out those that finished just now, or started again
    return [
        _to_public(project, r)
        for r in records
        if request_id is not None or (r.archived is not None) == archived
    ]


def get_writable_clause(user: User) -> Any:
    """A SQL predicate for projects a user can write to: their own, those
    of orgs they write for, and those granted them, or nested in one that
    is, since a grant is kept on the top-level project.
    """
    write_roles = [ROLE_IDS["write"], ROLE_IDS["admin"], ROLE_IDS["owner"]]
    granted = select(UserProjectAccess.project_id).where(
        UserProjectAccess.user_id == user.id,
        col(UserProjectAccess.role_id).in_(write_roles),
    )
    org_accounts = select(Account.id).where(
        col(Account.org_id).in_(
            select(UserOrgMembership.org_id).where(
                UserOrgMembership.user_id == user.id,
                col(UserOrgMembership.role_id).in_(write_roles),
            )
        )
    )
    return or_(
        Project.owner_account_id == user.account.id,
        col(Project.owner_account_id).in_(org_accounts),
        col(Project.id).in_(granted),
        col(Project.superproject_id).in_(granted),
    )


class ChangeSetToReview(ChangeSetPublic):
    owner_name: str
    project_name: str


@router.get("/user/change-sets/to-review")
def get_user_change_sets_to_review(
    session: SessionDep, current_user: CurrentUser, refresh: bool = True
) -> list[ChangeSetToReview]:
    """Others' submitted change sets, i.e., open pull requests, on projects
    the user owns or can write to, or answering their requests, latest
    first.
    """
    asked = select(CollabRequest.id).where(
        CollabRequest.created_by_user_id == current_user.id
    )
    query = (
        select(ChangeSet)
        .join(Project, col(Project.id) == ChangeSet.project_id)
        .where(
            ChangeSet.status == "submitted",
            col(ChangeSet.archived).is_(None),
            or_(
                col(ChangeSet.user_id).is_(None),
                ChangeSet.user_id != current_user.id,
            ),
            or_(
                get_writable_clause(current_user),
                col(ChangeSet.request_id).in_(asked),
            ),
        )
        .order_by(col(ChangeSet.updated).desc())
        .limit(50)
    )
    out = []
    for record in session.exec(query).all():
        project = session.get(Project, record.project_id)
        if project is None:
            continue
        # Merged or closed since, on GitHub, unless only counting
        if refresh:
            _refresh_status(session, project, current_user, record)
        if record.status != "submitted":
            continue
        out.append(
            ChangeSetToReview(
                **_to_public(project, record).model_dump(),
                owner_name=project.owner_account.name,
                project_name=project.address,
            )
        )
    return out


@router.post("/projects/{owner_name}/{project_name}/change-sets")
def post_project_change_set(
    owner_name: str,
    project_name: str,
    req: ChangeSetPost,
    session: SessionDep,
    current_user: CurrentUserOptional,
) -> ChangeSetCreated:
    """Start a change set, whose branch is made on its first save, if it
    could be saved.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    request: CollabRequest | None = None
    # Locked, so concurrent change sets can't both take its last use
    if req.request_token:
        request = get_request_by_token(session, req.request_token, lock=True)
    elif req.request_id:
        request = session.get(
            CollabRequest, req.request_id, with_for_update=True
        )
        # Only one sent to someone, or open to anyone who can read the
        # project, is known by its ID; others need the link
        if request is None or not (has_recipient(request) or is_open(request)):
            raise HTTPException(404, "Request not found")
    if request is not None and request.project_id != project.id:
        raise HTTPException(404, "Request not found")
    if request is not None and request.action == "view":
        raise HTTPException(409, "Request is to view")
    # Its uses are its change sets, too, e.g., of a link for anyone
    if request is not None and request.max_uses is not None:
        if get_n_uses(session, request) >= request.max_uses:
            raise HTTPException(409, "Request used up")
    _get_target(session, project, current_user, request, req.doc_path)
    if req.direct and not _can_save_directly(project, request):
        raise HTTPException(403, "Only editors can save directly")
    # Someone suggesting unasked asks to, as an inbound request
    if request is None and not can_write(project):
        assert current_user is not None
        request = CollabRequest(
            project_id=project.id,
            direction="inbound",
            created_by_user_id=current_user.id,
            action="suggest",
            target_kind="document" if req.doc_path else "project",
            target_path=req.doc_path,
            identity="github",
            title=req.title,
        )
        session.add(request)
    secret = None if current_user else secrets.token_urlsafe(32)
    # Numbered after the project's latest, trying again if another change
    # set took the number first
    for attempt in range(3):
        number = (
            session.exec(
                select(func.max(ChangeSet.number)).where(
                    ChangeSet.project_id == project.id
                )
            ).one()
            or 0
        ) + 1
        record = ChangeSet(
            project_id=project.id,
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
            secret_hash=hash_refresh_token(secret) if secret else None,
            request=request,
            number=number,
            title=req.title,
            doc_path=req.doc_path,
            direct=req.direct,
            branch="",
        )
        # The ID too, since subprojects share a repo; one saving straight to
        # the default branch gets its name on its first save
        if not req.direct:
            record.branch = f"calkit/changes/{number}-{record.id.hex[:7]}"
        session.add(record)
        try:
            session.commit()
            break
        except IntegrityError:
            session.rollback()
            if attempt == 2:
                raise HTTPException(409, "Couldn't number suggestion; retry")
    session.refresh(record)
    return ChangeSetCreated(
        **_to_public(project, record).model_dump(), secret=secret
    )


@router.get(
    "/projects/{owner_name}/{project_name}/change-sets/{change_set_id}"
)
def get_project_change_set(
    owner_name: str,
    project_name: str,
    change_set_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> ChangeSetState:
    """A change set of the user's, and what the editor builds on."""
    project = _get_project(owner_name, project_name, session, current_user)
    record = _get_record(session, project, current_user, change_set_id, secret)
    repo = get_repo(
        project=project, user=current_user, session=session, read_only=True
    )
    return _get_state(session, project, current_user, record, repo)[0]


@router.post(
    "/projects/{owner_name}/{project_name}/change-sets/{change_set_id}/files"
)
def post_project_change_set_file(
    owner_name: str,
    project_name: str,
    change_set_id: uuid.UUID,
    req: ChangeSetFile,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> ChangeSetState:
    """Save a file to a change set, making its branch, in a fork if it goes
    in one, on its first save.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    record = _get_record(session, project, current_user, change_set_id, secret)
    path = _normalize_artifact_file_path(req.path)
    # Workflows would run in the project's CI, or the editor's fork's
    if re.match(r"^\.(git|github)(/|$)", path, re.IGNORECASE):
        raise HTTPException(400, f"Can't save to {path}")
    repo = get_repo(
        project=project, user=current_user, session=session, read_only=True
    )
    state, token = _get_state(session, project, current_user, record, repo)
    if token is None:
        raise HTTPException(409, state.problem or "Can't save")
    # As far as what it answers covers
    _get_target(session, project, current_user, record.request, path)
    if state.head_sha != req.base and not state.exists:
        # Nothing to pull into yet
        raise HTTPException(409, "Project changed since loading; reload")
    # A comment goes in the text as it is, wherever that's got to
    if state.head_sha != req.base and req.comment is None:
        raise HTTPException(409, "Changed since loading; pull first")
    upstream = str(project.github_repo)
    if record.direct and not record.branch:
        record.branch = str(state.default_branch)
        record.repo = upstream
    if not state.exists:
        where = record.repo
        if where is None:
            token, _, in_fork = _get_target(
                session, project, current_user, record.request, path
            )
            where = upstream
            if in_fork:
                resp = _call_github(
                    "POST",
                    f"/repos/{upstream}/forks",
                    token,
                    json={"default_branch_only": True},
                )
                if not resp.ok:
                    raise HTTPException(
                        502, f"Couldn't fork {upstream}: {resp.text}"
                    )
                where = str(resp.json()["full_name"])
        # A new fork takes a moment to be ready, and an old one may need
        # syncing to have the commit
        for attempt in range(10):
            resp = _call_github(
                "POST",
                f"/repos/{where}/git/refs",
                token,
                json={"ref": f"refs/heads/{record.branch}", "sha": req.base},
            )
            # Already there if an earlier save got this far
            if resp.ok or (
                resp.status_code == 422 and "already exists" in resp.text
            ):
                break
            if resp.status_code in (401, 403):
                raise HTTPException(
                    502, f"Couldn't start suggestion: {resp.text}"
                )
            if where != upstream and attempt == 2:
                _call_github(
                    "POST",
                    f"/repos/{where}/merge-upstream",
                    token,
                    json={"branch": state.default_branch},
                )
            time.sleep(2)
        else:
            raise HTTPException(502, f"Couldn't start suggestion: {resp.text}")
        # Kept now, so a failed save below doesn't lose the branch
        record.repo = where
        session.add(record)
        session.commit()
        session.refresh(record)
    where = str(record.repo)
    in_fork = where != upstream
    repo_path = posixpath.join((project.path or "").strip("/"), path).lstrip(
        "/"
    )
    # Escaped, so a name like "%2egithub" or "a#b" can't become another path
    url_path = "/".join(quote(part, safe="") for part in repo_path.split("/"))
    existing = _call_github(
        "GET",
        f"/repos/{where}/contents/{url_path}",
        token,
        params={"ref": record.branch},
    )
    # Asked only to comment, the hub writes the comment, so nothing else
    # they send, e.g., what CI runs, reaches the file
    text = req.text
    if (
        req.comment is None
        and record.request is not None
        and record.request.action == "comment"
        and not can_write(project)
    ):
        raise HTTPException(409, "Only comments can be saved")
    if req.comment is not None:
        if not (existing.ok and existing.json().get("encoding") == "base64"):
            raise HTTPException(409, f"Comments can't go in {path}")
        old = base64.b64decode(existing.json()["content"]).decode()
        comment = req.comment
        if comment.pdf_path and comment.pdf_highlight:
            comment = _place_on_pdf(
                session,
                owner_name,
                project_name,
                current_user,
                path,
                old,
                comment,
            )
        text = add_comment_to_text(
            path, old, comment, get_suggester(current_user, record)
        )
    if text is None:
        raise HTTPException(400, "Text needed")
    message = req.message or f"Edit {path}"
    body: dict[str, Any] = {
        "content": base64.b64encode(text.encode()).decode(),
        "branch": record.branch,
    }
    # The App commits on the editor's behalf; in a fork it's them already.
    # GitHub credits a commit to whoever has its email, so it's only an
    # author's if it's theirs for sure, and otherwise named in the message,
    # where it isn't linked to anyone.
    author_email: str | None = None
    if current_user and current_user.email_verified:
        author_email = current_user.email
    elif current_user and current_user.github_username:
        author_email = (
            f"{current_user.github_username}@users.noreply.github.com"
        )
    # An unverified email never goes in a commit, which is in the project's
    # history for good, and a name no one signed in for is marked as such
    if not in_fork and author_email and current_user:
        body["author"] = {
            "name": current_user.full_name or current_user.account.name,
            "email": author_email,
        }
    elif not in_fork:
        message = (
            f"{message}\n\nSuggested-by: {get_suggester(current_user, record)}"
        )
    body["message"] = message
    if existing.ok and isinstance(existing.json(), dict):
        body["sha"] = existing.json()["sha"]
    resp = _call_github(
        "PUT", f"/repos/{where}/contents/{url_path}", token, json=body
    )
    if resp.status_code == 409:
        raise HTTPException(409, "Changed since loading; pull first")
    if not resp.ok:
        raise HTTPException(502, f"Couldn't save {path}: {resp.text}")
    commit_sha = str(resp.json()["commit"]["sha"])
    if not in_fork:
        expire_shared_read_clone(project, record.branch, head=commit_sha)
    record.commit_shas = [*record.commit_shas, commit_sha]
    record.updated = utcnow()
    # An edit's done as it's saved
    if record.direct:
        _complete(session, record, current_user)
    session.add(record)
    session.commit()
    session.refresh(record)
    state = _get_state(session, project, current_user, record, repo)[0]
    if record.direct:
        state.head_sha = commit_sha
    return state


@router.post(
    "/projects/{owner_name}/{project_name}/change-sets/{change_set_id}/pull"
)
def post_project_change_set_pull(
    owner_name: str,
    project_name: str,
    change_set_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> ChangeSetState:
    """Merge the default branch into a change set, bringing in changes made
    there since it started.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    record = _get_record(session, project, current_user, change_set_id, secret)
    if record.direct:
        raise HTTPException(400, "Saved straight to default branch")
    repo = get_repo(
        project=project, user=current_user, session=session, read_only=True
    )
    state, token = _get_state(session, project, current_user, record, repo)
    if token is None or not state.exists:
        raise HTTPException(400, state.problem or "Nothing saved yet")
    where = str(record.repo)
    in_fork = where != project.github_repo
    # A fork's default branch is caught up first, as what's merged
    if in_fork:
        resp = _call_github(
            "POST",
            f"/repos/{where}/merge-upstream",
            token,
            json={"branch": state.default_branch},
        )
        if not resp.ok:
            raise HTTPException(
                409,
                f"Couldn't update {state.default_branch} in {where}; "
                "update it on GitHub",
            )
    resp = _call_github(
        "POST",
        f"/repos/{where}/merges",
        token,
        json={
            "base": record.branch,
            "head": state.default_branch,
            "commit_message": f"Merge {state.default_branch} into change set",
        },
    )
    if resp.status_code == 409:
        raise HTTPException(
            409, f"Conflicts with {state.default_branch}; resolve on GitHub"
        )
    # Change sets' tokens can't write workflows, which would run in CI
    if resp.status_code not in (201, 204) and "workflow" in resp.text:
        raise HTTPException(
            409,
            f"{state.default_branch} changed workflows; pull on GitHub",
        )
    if resp.status_code not in (201, 204):
        raise HTTPException(502, f"Couldn't pull: {resp.text}")
    if resp.status_code == 201:
        commit_sha = str(resp.json()["sha"])
        if not in_fork:
            expire_shared_read_clone(project, record.branch, head=commit_sha)
        record.commit_shas = [*record.commit_shas, commit_sha]
        record.updated = utcnow()
        session.add(record)
        session.commit()
        session.refresh(record)
    return _get_state(session, project, current_user, record, repo)[0]


@router.post(
    "/projects/{owner_name}/{project_name}/change-sets/{change_set_id}/submit"
)
def post_project_change_set_submission(
    owner_name: str,
    project_name: str,
    change_set_id: uuid.UUID,
    req: ChangeSetSubmission,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> ChangeSetState:
    """Submit a change set for review as a pull request, completing the
    request it answers. Saving to it after updates the pull request.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    record = _get_record(session, project, current_user, change_set_id, secret)
    if record.direct:
        raise HTTPException(400, "Saved straight to default branch")
    # One answering a request someone must sign in for, e.g., after saving
    # before they did, is submitted signed in
    if (
        current_user is None
        and record.request is not None
        and record.request.identity != "anyone"
    ):
        raise HTTPException(409, "Sign in to submit")
    repo = get_repo(
        project=project, user=current_user, session=session, read_only=True
    )
    state, token = _get_state(session, project, current_user, record, repo)
    if token is None or not state.exists:
        raise HTTPException(400, state.problem or "Nothing saved yet")
    upstream = str(project.github_repo)
    head = f"{str(record.repo).split('/')[0]}:{record.branch}"
    name = get_suggester(current_user, record)
    note = f"\n\n{req.body.strip()}" if req.body and req.body.strip() else ""
    resp = _call_github(
        "GET",
        f"/repos/{upstream}/pulls",
        token,
        params={"head": head, "state": "open"},
    )
    if resp.ok and resp.json():
        number = int(resp.json()[0]["number"])
    else:
        resp = _call_github(
            "POST",
            f"/repos/{upstream}/pulls",
            token,
            json={
                "title": req.title,
                "head": head,
                "base": state.default_branch,
                "body": f"Suggested by {name} on Calkit.{note}",
                "maintainer_can_modify": True,
            },
        )
        if not resp.ok:
            raise HTTPException(502, f"Couldn't submit: {resp.text}")
        number = int(resp.json()["number"])
    # Theirs from now on, by their account rather than the secret
    if current_user is not None and record.user_id is None:
        record.user_id = current_user.id
        record.secret_hash = None
        record.author_name = None
        record.author_email = None
    record.title = req.title
    record.pr_number = number
    record.status = "submitted"
    record.updated = utcnow()
    _complete(session, record, current_user)
    session.add(record)
    session.commit()
    session.refresh(record)
    return _get_state(session, project, current_user, record, repo)[0]


@router.patch(
    "/projects/{owner_name}/{project_name}/change-sets/{change_set_id}"
)
def patch_project_change_set(
    owner_name: str,
    project_name: str,
    change_set_id: uuid.UUID,
    req: ChangeSetPatch,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> ChangeSetPublic:
    """Rename a change set, or archive it once its work is done, or bring it
    back.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    record = _get_record(session, project, current_user, change_set_id, secret)
    if req.title is not None:
        record.title = req.title
    if req.archived is not None:
        record.archived = utcnow() if req.archived else None
    record.updated = utcnow()
    session.add(record)
    session.commit()
    session.refresh(record)
    return _to_public(project, record)


@router.delete(
    "/projects/{owner_name}/{project_name}/change-sets/{change_set_id}"
)
def delete_project_change_set(
    owner_name: str,
    project_name: str,
    change_set_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> ChangeSetPublic:
    """Close a change set that wasn't submitted, archiving it, and leaving
    its branch, if any, on GitHub.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    record = _get_record(session, project, current_user, change_set_id, secret)
    if record.status != "open":
        raise HTTPException(400, "Close its pull request on GitHub instead")
    record.status = "closed"
    record.archived = record.archived or utcnow()
    record.updated = utcnow()
    session.add(record)
    session.commit()
    session.refresh(record)
    return _to_public(project, record)
