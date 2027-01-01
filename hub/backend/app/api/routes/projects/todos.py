"""Todos: what someone has to do on a project, like GitHub issues and pull
requests flattened into one thing: a plain ask, e.g., to review a draft or
try another fit, a comment to address, or suggested changes to review.

One person owns each, or, with no assignee, the project's writers, or, for
one sent through a link anyone can use, whoever has it. Sending one grants
what doing it needs, e.g., commenting on a document, to the assignee, or
through a link, emailed to someone without an account. Its conversation is
its replies, which pass the turn between whoever made it and whoever it's
assigned to, and what comes back answering it, e.g., a reviewer's comments,
are todos of their own, whose parent it is.

Comment and suggestion todos are made in ``comment_todos`` and
``suggestions``, since they carry more.
"""

import json
import logging
import re
import secrets
import time
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any, Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, and_, col, func, or_, select

import app.projects
from app import github, mixpanel, users
from app.api.deps import CurrentUser, CurrentUserOptional, SessionDep
from app.api.routes.projects.access import (
    LINK_DAYS,
    Action,
    Identity,
    PartAccessPost,
    check_email_limit,
    check_grantable,
    get_current_link,
    get_link_problem,
    get_link_url,
    get_project_with_access,
    get_url,
    get_user_access_for_path,
    make_link,
    normalize_target_path,
    notify,
    revoke_link,
    send_todo_email,
)
from app.api.routes.projects.core import (
    _github_token_for_repo,
    _make_github_authorship_prefix,
)
from app.config import settings
from app.core import utcnow
from app.models import (
    Account,
    Project,
    ProjectAccessLink,
    ProjectComment,
    ProjectPartAccess,
    Release,
    ReleaseComment,
    Todo,
    TodoReply,
    User,
    UserOrgMembership,
    UserProjectAccess,
)
from app.models.core import ROLE_IDS
from app.security import decrypt_secret, hash_refresh_token

logger = logging.getLogger(__name__)

router = APIRouter()

# What makes a to-do made by someone not signed in theirs, which their
# browser keeps
SecretHeader = Header(default=None, alias="X-Todo-Secret")


class TodoPost(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    body: str | None = Field(default=None, max_length=20_000)
    due: datetime | None = None
    # What it's about, e.g., section "conclusion" of "paper/paper.tex",
    # which may not exist yet
    target_kind: str | None = Field(default=None, max_length=32)
    target_path: str | None = Field(default=None, max_length=1024)
    target_key: str | None = Field(default=None, max_length=255)
    parent_number: int | None = None
    # Who it's for: a Calkit user, or an email, sent a link of their own if
    # they have no account, or else the project's writers
    assignee_account_name: str | None = Field(default=None, max_length=255)
    assignee_email: EmailStr | None = None
    assignee_name: str | None = Field(default=None, max_length=255)
    # For whoever makes it, e.g., a note of something they mean to do
    assign_self: bool = False
    # What doing it needs, granted on its target, or what encloses it
    grant: Action | None = None
    # Whether comments go straight into the source; by default, a personal
    # link's do
    trusted: bool | None = None
    # Whether what they suggest goes in a fork of their own, which needs
    # them signed in with GitHub, even with a link, rather than on a branch
    # in the project's repo
    in_fork: bool = False
    # A link anyone can use for it, rather than a person
    link: bool = False
    link_identity: Identity = "anyone"
    expires_days: int | None = Field(default=None, ge=1, le=365)
    send_email: bool = True


# A board's lanes
Lane = Literal["backlog", "ready", "in_progress", "awaiting", "done"]


class TodoPublic(BaseModel):
    id: uuid.UUID
    number: int
    owner_name: str
    project_name: str
    title: str | None = None
    body: str | None = None
    due: datetime | None = None
    target_kind: str | None = None
    target_path: str | None = None
    target_key: str | None = None
    kind: Literal["comment", "suggestion"] | None = None
    parent_number: int | None = None
    # Who made it, marked when no one signed in for the name
    creator: str
    creator_account_name: str | None = None
    # Who it's for: a user, an email, a link's recipient or whoever has it,
    # or, with none of those, the project's writers
    assignee: str | None = None
    assignee_account_name: str | None = None
    assignee_email: str | None = None
    has_link: bool = False
    waiting_on: Literal["assignee", "creator"]
    status: Literal["open", "done", "dismissed"]
    stage: Literal["backlog", "ready", "in_progress"] = "ready"
    # Where it is on a board
    lane: Lane = "ready"
    closed: datetime | None = None
    reminded: datetime | None = None
    created: datetime
    updated: datetime
    n_replies: int = 0
    # What came back answering it, e.g., a reviewer's comments
    n_children: int = 0
    n_children_open: int = 0
    # Whether it's the user's own, or whoever has its secret
    mine: bool = False
    # Whether the user's turn it is
    needs_user: bool = False
    # Whether the user can open its project, which someone it's assigned to
    # can't once they've lost access, though it's still listed for them
    has_access: bool = True
    # A comment's document, source file, where, and state
    doc_path: str | None = None
    path: str | None = None
    highlight: str | None = None
    pdf_highlight: dict[str, Any] | None = None
    thread_id: str | None = None
    comment_state: Literal["pending", "in_source", "rejected"] | None = None
    # A suggestion's branch, the fork it's in, if any, and pull request
    branch: str | None = None
    fork: str | None = None
    pr_number: int | None = None
    # Whether its pull request can't merge until conflicts are resolved
    pr_conflicts: bool = False
    pr_url: str | None = None
    direct: bool = False
    suggestion_state: (
        Literal["draft", "submitted", "merged", "closed"] | None
    ) = None
    n_commits: int = 0
    # The GitHub issue it was made from
    issue_number: int | None = None
    issue_url: str | None = None
    # The link it was sent through, for whoever can copy it again
    link_url: str | None = None


class TodoCreated(TodoPublic):
    # For someone not signed in, what makes it and later ones theirs, shown
    # only when it's made
    secret: str | None = None
    emailed: bool = False
    notified: bool = False


def get_lane(todo: Todo) -> Lane:
    if todo.status != "open":
        return "done"
    return "awaiting" if todo.waiting_on == "creator" else todo.stage


class TodoPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    body: str | None = Field(default=None, max_length=20_000)
    due: datetime | None = None
    clear_due: bool = False
    status: Literal["open", "done", "dismissed"] | None = None
    waiting_on: Literal["assignee", "creator"] | None = None
    # Moved on a board, which sets its status, whose turn it is, and stage
    lane: Lane | None = None
    assignee_account_name: str | None = Field(default=None, max_length=255)
    # To the project's writers
    unassign: bool = False


class TodoReplyPost(BaseModel):
    # None only closes it
    body: str | None = Field(default=None, min_length=1, max_length=20_000)
    # Closing it too
    status: Literal["done", "dismissed"] | None = None


class TodoReplyPublic(BaseModel):
    id: uuid.UUID
    author: str
    account_name: str | None = None
    body: str
    created: datetime


def get_project(
    owner_name: str,
    project_name: str,
    session: Session,
    user: User | None,
    github: bool = False,
) -> Project:
    """A project the user, or whoever has the request's link, can read,
    with a GitHub repo, if that's needed."""
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=user,
        min_access_level="read",
    )
    if github and not project.github_repo:
        raise HTTPException(409, "Project has no GitHub repo")
    return project


def get_user_name(user: User) -> str:
    account = user.account.name
    # On one line, so a name can't add trailers to commit messages
    name = " ".join((user.full_name or "").split())
    return f"{name} (@{account})" if name else account


def get_creator_name(todo: Todo) -> str:
    """Who made a todo, for its card and its commits: a user, a link's
    recipient, vouched for by whoever sent it, or a name anyone could give,
    marked as such."""
    if todo.created_by is not None:
        return get_user_name(todo.created_by)
    if todo.link is not None and todo.link.recipient_name:
        return todo.link.recipient_name
    return f"{todo.guest_name or 'Someone with link'} (not signed in)"


def get_trailer(todo: Todo) -> str:
    """The trailer crediting a todo's creator in a commit someone else
    makes: as a co-author, linked to their GitHub account by its no-reply
    address, since the email they signed in with may be private there, or
    to whichever account has their email, only if it's theirs for sure,
    i.e., verified, or vouched for by whoever sent them a link, and
    otherwise named, unlinked."""
    user = todo.created_by
    if user is not None:
        # On one line, so a name can't add trailers of its own
        name = " ".join((user.full_name or user.account.name).split())
        if user.github_username:
            email = f"{user.github_username}@users.noreply.github.com"
            return f"Co-authored-by: {name} <{email}>"
        if user.email_verified:
            return f"Co-authored-by: {name} <{user.email}>"
        return f"Suggested-by: {get_user_name(user)}"
    link = todo.link
    if link is not None and link.recipient_name and link.recipient_email:
        return (
            f"Co-authored-by: {link.recipient_name} <{link.recipient_email}>"
        )
    return f"Suggested-by: {get_creator_name(todo)}"


def is_mine(todo: Todo, user: User | None, secret: str | None) -> bool:
    """Whether a user made a todo, or whoever has its secret, or the link
    the request came with, for one made through a personal link."""
    if user is not None and todo.created_by_user_id == user.id:
        return True
    if (
        todo.created_by_user_id is None
        and todo.secret_hash
        and secret
        and secrets.compare_digest(
            hash_refresh_token(secret), todo.secret_hash
        )
    ):
        return True
    token = app.projects.link_token.get()
    link = todo.link
    return bool(
        user is None
        and token
        and todo.created_by_user_id is None
        and todo.secret_hash is None
        and link is not None
        and link.recipient_name
        and get_link_problem(link, None) is None
        and secrets.compare_digest(hash_refresh_token(token), link.token_hash)
    )


def is_link_holder(session: Session, todo: Todo, user: User | None) -> bool:
    """Whether the request came with the usable link a todo was sent
    through."""
    link = get_current_link(session)
    return (
        link is not None
        and link.todo_id == todo.id
        and get_link_problem(link, user) is None
    )


def is_assignee(
    session: Session, project: Project, todo: Todo, user: User | None
) -> bool:
    """Whether it's a user's, or the link holder's, to do."""
    if user is not None:
        if todo.assignee_user_id == user.id:
            return True
        if (
            todo.assignee_email
            and todo.assignee_user_id is None
            and user.email_verified
            and user.email.lower() == todo.assignee_email.lower()
        ):
            return True
    if todo.assignee_user_id is None and not todo.assignee_email:
        links = get_links(session, [todo.id])
        if not links.get(todo.id):
            return project.current_user_can_write
    return is_link_holder(session, todo, user)


def can_see(
    project: Project, todo: Todo, user: User | None, secret: str | None
) -> bool:
    """Whether someone who can read a project can see a todo on it, which
    is all of them, as with GitHub issues, but what's pending on the hub,
    e.g., an untrusted person's comment, or a draft, which only whoever
    made it and the project's writers see."""
    staged = todo.comment_state in ("pending", "rejected") or (
        todo.suggestion_state == "draft"
    )
    return (
        not staged
        or project.current_user_can_write
        or is_mine(todo, user, secret)
    )


def get_links(
    session: Session, todo_ids: Sequence[uuid.UUID]
) -> dict[uuid.UUID, list[ProjectAccessLink]]:
    """The links todos were sent through, by todo."""
    out: dict[uuid.UUID, list[ProjectAccessLink]] = {}
    if not todo_ids:
        return out
    for link in session.exec(
        select(ProjectAccessLink).where(
            col(ProjectAccessLink.todo_id).in_(todo_ids)
        )
    ).all():
        assert link.todo_id is not None
        out.setdefault(link.todo_id, []).append(link)
    return out


def to_public_list(
    session: Session,
    todos: Sequence[Todo],
    user: User | None,
    secret: str | None = None,
    projects: dict[uuid.UUID, Project] | None = None,
) -> list[TodoPublic]:
    """Todos as shown, counting what's on each in a few queries, with the
    user's access to their projects, if known."""
    ids = [t.id for t in todos]
    n_replies: dict[uuid.UUID, int] = {}
    children: dict[uuid.UUID, tuple[int, int]] = {}
    parents: dict[uuid.UUID, int] = {}
    if ids:
        n_replies = dict(
            session.exec(
                select(TodoReply.todo_id, func.count())
                .where(col(TodoReply.todo_id).in_(ids))
                .group_by(col(TodoReply.todo_id))
            ).all()
        )
        for parent_id, status, n in session.exec(
            select(Todo.parent_id, Todo.status, func.count())
            .where(col(Todo.parent_id).in_(ids))
            .group_by(col(Todo.parent_id), col(Todo.status))
        ).all():
            assert parent_id is not None
            total, n_open = children.get(parent_id, (0, 0))
            children[parent_id] = (
                total + n,
                n_open + (n if status == "open" else 0),
            )
        parent_ids = [t.parent_id for t in todos if t.parent_id]
        if parent_ids:
            parents = dict(
                session.exec(
                    select(Todo.id, Todo.number).where(
                        col(Todo.id).in_(parent_ids)
                    )
                ).all()
            )
    links = get_links(session, ids)
    out = []
    for t in todos:
        known = (projects or {}).get(t.project_id)
        project = known or t.project
        writer = project.current_user_can_write
        anchor = t.anchor or {}
        pdf = anchor.get("pdf_highlight")
        upstream = project.github_repo
        todo_links = links.get(t.id, [])
        assignee = None
        if t.assignee is not None:
            assignee = get_user_name(t.assignee)
        elif t.assignee_email:
            knows = writer or (
                user is not None and t.created_by_user_id == user.id
            )
            assignee = t.assignee_email if knows else "Someone by email"
        elif todo_links:
            assignee = todo_links[0].recipient_name or "Anyone with link"
        mine = is_mine(t, user, secret)
        own_turn = t.status == "open" and (
            (t.waiting_on == "creator" and mine)
            or (
                t.waiting_on == "assignee"
                and user is not None
                # Not a draft, which isn't anyone's to review yet
                and t.suggestion_state != "draft"
                and (
                    t.assignee_user_id == user.id
                    or (
                        t.assignee_user_id is None
                        and not t.assignee_email
                        and not todo_links
                        and writer
                    )
                )
            )
        )
        n_total, n_open = children.get(t.id, (0, 0))
        out.append(
            TodoPublic(
                id=t.id,
                number=t.number,
                owner_name=project.owner_account.name,
                project_name=project.address,
                title=t.title,
                body=t.body,
                due=t.due,
                target_kind=t.target_kind,
                target_path=t.target_path,
                target_key=t.target_key,
                kind=t.kind,
                parent_number=parents.get(t.parent_id)
                if t.parent_id
                else None,
                creator=get_creator_name(t),
                creator_account_name=t.created_by.account.name
                if t.created_by
                else None,
                assignee=assignee,
                assignee_account_name=t.assignee.account.name
                if t.assignee
                else None,
                assignee_email=t.assignee_email
                if writer
                or (user is not None and t.created_by_user_id == user.id)
                else None,
                has_link=bool(todo_links),
                waiting_on=t.waiting_on,
                status=t.status,
                stage=t.stage,
                lane=get_lane(t),
                closed=t.closed,
                reminded=t.reminded,
                created=t.created,
                updated=t.updated,
                n_replies=n_replies.get(t.id, 0),
                n_children=n_total,
                n_children_open=n_open,
                mine=mine,
                needs_user=own_turn,
                has_access=known is None
                or known.current_user_access is not None,
                doc_path=t.doc_path,
                path=t.path,
                highlight=anchor.get("highlight")
                or ((pdf or {}).get("content") or {}).get("text"),
                pdf_highlight=pdf,
                thread_id=t.thread_id,
                comment_state=t.comment_state,
                branch=t.branch,
                fork=t.repo if t.repo and t.repo != upstream else None,
                pr_number=t.pr_number,
                pr_conflicts=bool(t.pr_conflicts)
                and t.suggestion_state == "submitted",
                pr_url=f"https://github.com/{upstream}/pull/{t.pr_number}"
                if t.pr_number
                else None,
                direct=t.direct,
                suggestion_state=t.suggestion_state,
                n_commits=len(t.commit_shas),
                issue_number=t.issue_number,
                issue_url=f"https://github.com/{upstream}/issues/{t.issue_number}"
                if t.issue_number
                else None,
                link_url=next(
                    (
                        url
                        for lk in todo_links
                        if (url := get_link_url(lk, user, project))
                    ),
                    None,
                ),
            )
        )
    return out


def to_public(
    session: Session, todo: Todo, user: User | None, secret: str | None = None
) -> TodoPublic:
    return to_public_list(session, [todo], user, secret)[0]


def add_todo(session: Session, todo: Todo) -> Todo:
    """Add a todo numbered after its project's latest, trying again if
    another took the number first, and commit it."""
    for attempt in range(3):
        todo.number = (
            session.exec(
                select(func.max(Todo.number)).where(
                    Todo.project_id == todo.project_id
                )
            ).one()
            or 0
        ) + 1
        session.add(todo)
        try:
            session.commit()
            break
        except IntegrityError:
            session.rollback()
            if attempt == 2:
                raise HTTPException(409, "Couldn't number to-do; retry")
    session.refresh(todo)
    return todo


def get_todo(session: Session, project: Project, number: int) -> Todo:
    todo = session.exec(
        select(Todo).where(
            Todo.project_id == project.id, Todo.number == number
        )
    ).first()
    if todo is None:
        raise HTTPException(404, "To-do not found")
    return todo


def get_parent(
    session: Session, project: Project, number: int | None
) -> Todo | None:
    return get_todo(session, project, number) if number is not None else None


def set_status(
    todo: Todo, status: Literal["open", "done", "dismissed"]
) -> None:
    if status == todo.status:
        return
    todo.status = status
    todo.closed = None if status == "open" else utcnow()
    todo.updated = utcnow()


def get_writable_clause(user: User) -> Any:
    """A SQL predicate for projects a user can write to: their own, those
    of orgs they write for, and those granted them, or nested in one that
    is, since a grant is kept on the top-level project.
    """
    granted = select(UserProjectAccess.project_id).where(
        UserProjectAccess.user_id == user.id,
        or_(
            col(UserProjectAccess.role_id) >= ROLE_IDS["write"],
            # A collaborator on its GitHub repo, given no role here
            and_(
                col(UserProjectAccess.role_id).is_(None),
                col(UserProjectAccess.github_access).in_(["write", "admin"]),
            ),
        ),
    )
    # An org's plain members only read its projects
    org_accounts = select(Account.id).where(
        col(Account.org_id).in_(
            select(UserOrgMembership.org_id).where(
                UserOrgMembership.user_id == user.id,
                col(UserOrgMembership.role_id) >= ROLE_IDS["admin"],
            )
        )
    )
    return or_(
        Project.owner_account_id == user.account.id,
        col(Project.owner_account_id).in_(org_accounts),
        col(Project.id).in_(granted),
        col(Project.superproject_id).in_(granted),
    )


def get_frontend_url(project: Project, number: int) -> str:
    return (
        f"{settings.frontend_host.rstrip('/')}/{project.owner_account.name}/"
        f"{project.address}/todo?todo={number}"
    )


# How long a project's GitHub issues are taken as read
ISSUES_TTL_SECONDS = 60
# How long GitHub may take to list an issue just made or reopened
ISSUE_LAG_SECONDS = 120
_ISSUES_CHECKED: dict[uuid.UUID, float] = {}


def get_repo_projects(session: Session, project: Project) -> list[Project]:
    """Projects sharing ``project``'s repo: itself alone for a nested
    submodule, and otherwise every project at its repo's root or subfolders.
    """
    if project.superproject_id is not None and project.path is None:
        return [project]
    found = app.projects.get_repo_projects(session, project.git_repo_url)
    return (
        found if any(p.id == project.id for p in found) else [*found, project]
    )


def get_unlinked_owner(projects: Sequence[Project]) -> Project:
    """Which of a repo's projects its issues and pull requests go to when
    they aren't tied to one: the project at its root, or else the oldest.
    """
    return min(
        projects,
        key=lambda p: (
            p.path is not None,
            p.superproject_id is not None,
            p.created or datetime.min,
            p.id,
        ),
    )


def import_issues(session: Session, project: Project, user: User) -> None:
    """Record the project's open GitHub issues as todos for its writers, so
    everything to do is listed together, and catch up those closed or
    reopened there, unless checked lately.

    In a monorepo, an issue made from a comment on a project, or from its
    to-do, belongs to that project, and any other to the one from
    ``get_unlinked_owner``.
    """
    upstream = project.github_repo
    if not upstream:
        return
    now = time.monotonic()
    if now - _ISSUES_CHECKED.get(project.id, -1e9) < ISSUES_TTL_SECONDS:
        return
    _ISSUES_CHECKED[project.id] = now
    try:
        token = _github_token_for_repo(session, user, upstream)
        if token is None:
            return
        resp = github.call_api(
            "GET",
            f"/repos/{upstream}/issues",
            token,
            params={"state": "open", "per_page": 100},
        )
    except HTTPException:
        return
    if not resp.ok or not isinstance(resp.json(), list):
        return
    # Pull requests are issues to GitHub, and suggestions here
    issues = {
        int(i["number"]): i for i in resp.json() if "pull_request" not in i
    }
    repo_projects = get_repo_projects(session, project)
    repo_ids = [p.id for p in repo_projects]
    # Which project each folder is, or was before it was moved
    path_owners: dict[str | None, uuid.UUID] = {
        x.path: x.project_id
        for x in sorted(
            (x for p in repo_projects for x in p.former_locations),
            key=lambda x: x.created,
        )
    }
    path_owners.update({p.path: p.id for p in repo_projects})
    owns_unlinked = get_unlinked_owner(repo_projects).id == project.id
    # Read after GitHub's response, so any made meanwhile are known
    known: dict[int | None, Todo] = {}
    others: dict[int | None, Todo] = {}
    for todo in session.exec(
        select(Todo).where(
            col(Todo.project_id).in_(repo_ids),
            col(Todo.issue_number).is_not(None),
        )
    ).all():
        rows = known if todo.project_id == project.id else others
        rows[todo.issue_number] = todo
    # One missing from a full page may only be further down the list
    complete = len(resp.json()) < 100
    for number, todo in known.items():
        if number in issues and todo.status != "open":
            set_status(todo, "open")
        elif (
            number not in issues
            and todo.status == "open"
            and complete
            # One just made may not be listed yet
            and todo.updated < utcnow() - timedelta(seconds=ISSUE_LAG_SECONDS)
        ):
            set_status(todo, "done")
        else:
            continue
        session.add(todo)
    session.commit()
    # Those made from comments on something, e.g., a figure or a release,
    # belong to that comment's project
    commented: dict[str | None, ProjectComment] = {}
    own_urls: set[str | None] = set()
    other_urls: set[str | None] = set()
    for c in session.exec(
        select(ProjectComment).where(
            col(ProjectComment.project_id).in_(repo_ids),
            col(ProjectComment.external_url).is_not(None),
        )
    ).all():
        if c.project_id == project.id:
            commented[c.external_url] = c
            own_urls.add(c.external_url)
        else:
            other_urls.add(c.external_url)
    for url, release_project_id in session.exec(
        select(ReleaseComment.external_url, Release.project_id)
        .join(Release, col(Release.id) == col(ReleaseComment.release_id))
        .where(
            col(Release.project_id).in_(repo_ids),
            col(ReleaseComment.external_url).is_not(None),
            col(ReleaseComment.parent_id).is_(None),
        )
    ).all():
        (own_urls if release_project_id == project.id else other_urls).add(url)
    # Oldest first, so they're numbered and dated in the order they were made
    for number, issue in sorted(issues.items()):
        html_url = issue.get("html_url")
        comment = commented.get(html_url)
        body, details = split_issue_body(issue.get("body"))
        if number in known and known[number].kind:
            continue
        if number in known:
            # Edits made there, and what it's about, if not known yet
            todo = known[number]
            title = str(issue.get("title") or "")[:255] or None
            target = (
                (comment.artifact_type, comment.artifact_path)
                if comment is not None and todo.target_path is None
                else (todo.target_kind, todo.target_path)
            )
            if (todo.title, todo.body, todo.target_kind, todo.target_path) != (
                title,
                body,
                *target,
            ):
                todo.title, todo.body = title, body
                todo.target_kind, todo.target_path = target
                session.add(todo)
                session.commit()
            continue
        if number in others:
            # Imported elsewhere before its comment was known to be here, so
            # take it over, unless access or other to-dos hang off it there
            todo = others[number]
            if html_url not in own_urls or html_url in other_urls or todo.kind:
                continue
            held = [
                session.exec(
                    select(ProjectAccessLink.id).where(
                        ProjectAccessLink.todo_id == todo.id
                    )
                ).first(),
                session.exec(
                    select(ProjectPartAccess.id).where(
                        ProjectPartAccess.todo_id == todo.id
                    )
                ).first(),
                session.exec(
                    select(Todo.id).where(Todo.parent_id == todo.id)
                ).first(),
            ]
            if any(held):
                continue
            last = session.exec(
                select(func.max(Todo.number)).where(
                    Todo.project_id == project.id
                )
            ).one()
            todo.project_id, todo.number = project.id, (last or 0) + 1
            if comment is not None and todo.target_path is None:
                todo.target_kind = comment.artifact_type
                todo.target_path = comment.artifact_path
            session.add(todo)
            try:
                session.commit()
            except IntegrityError:
                # Numbered by another listing at once; it's moved next time
                session.rollback()
                return
            continue
        if html_url not in own_urls:
            if html_url in other_urls:
                continue
            # One whose folder has no project now is like any other
            issue_path = details.get("path")
            if isinstance(issue_path, str) and issue_path in path_owners:
                if path_owners[issue_path] != project.id:
                    continue
            elif not owns_unlinked:
                continue
        login = (issue.get("user") or {}).get("login") or ""
        times = {}
        for field, key in (
            ("created", "created_at"),
            ("updated", "updated_at"),
        ):
            try:
                times[field] = datetime.fromisoformat(
                    str(issue.get(key)).replace("Z", "+00:00")
                ).replace(tzinfo=None)
            except ValueError:
                continue
        author = (
            users.get_user_by_github_username(
                session=session, github_username=login
            )
            if login
            else None
        )
        try:
            add_todo(
                session,
                Todo(
                    project_id=project.id,
                    number=0,
                    title=str(issue.get("title") or "")[:255] or None,
                    body=body,
                    created_by_user_id=author.id if author else None,
                    guest_name=None if author else login or None,
                    issue_number=number,
                    stage=details.get("stage")
                    if details.get("stage") in ("ready", "in_progress")
                    else "backlog",
                    target_kind=comment.artifact_type if comment else None,
                    target_path=comment.artifact_path if comment else None,
                    **times,
                ),
            )
        except HTTPException:
            # Numbered by another listing at once; it's found next time
            return


# A to-do's details, kept in a comment at the end of its GitHub issue
ISSUE_DETAILS = re.compile(r"\s*<!-- calkit-todo (\{.*?\}) -->\s*$", re.S)


def get_issue_body(todo: Todo, project: Project | None = None) -> str:
    """A to-do's body as its GitHub issue has it: ending with a comment,
    which GitHub doesn't show, holding what an issue has no place for,
    e.g., its stage, and its folder when it's in a monorepo subfolder.
    """
    details: dict[str, Any] = {
        "number": todo.number,
        "stage": todo.stage,
        "waiting_on": todo.waiting_on,
        "due": todo.due.date().isoformat() if todo.due else None,
    }
    if project is not None and project.path:
        details["path"] = project.path
    return (
        f"{todo.body or ''}\n\n<!-- calkit-todo {json.dumps(details)} -->"
    ).lstrip()


def split_issue_body(body: str | None) -> tuple[str | None, dict[str, Any]]:
    """A GitHub issue's body without the to-do's details at its end, and
    those details."""
    text = body or ""
    match = ISSUE_DETAILS.search(text)
    if match is None:
        return text or None, {}
    try:
        details = json.loads(match.group(1))
    except ValueError:
        details = {}
    return text[: match.start()] or None, (
        details if isinstance(details, dict) else {}
    )


def add_issue(
    session: Session, project: Project, user: User, todo: Todo
) -> None:
    """Mirror a to-do to a new GitHub issue, so it's in the repo's own list
    too, if whoever made it can make one there.
    """
    upstream = project.github_repo
    if not upstream:
        return
    try:
        token = _github_token_for_repo(session, user, upstream)
        resp = (
            github.call_api(
                "POST",
                f"/repos/{upstream}/issues",
                token,
                json={
                    "title": todo.title,
                    "body": get_issue_body(todo, project),
                },
            )
            if token
            else None
        )
    except HTTPException:
        resp = None
    if resp is None or not resp.ok:
        logger.warning("No GitHub issue made for to-do in %s", upstream)
        return
    todo.issue_number = int(resp.json()["number"])
    session.add(todo)


def sync_issue(
    session: Session,
    project: Project,
    user: User | None,
    todo: Todo,
    strict: bool = False,
) -> None:
    """Bring the GitHub issue a to-do is mirrored to up to date with it:
    open or closed, its title, and its body, with the to-do's details.
    Failing is an error only if strict, e.g., when closing it.
    """
    upstream = project.github_repo
    if not todo.issue_number or not upstream:
        return
    # The thread the issue was made from, e.g., a figure's comment, is
    # resolved with it
    root = get_issue_thread(session, project, todo)
    if root is not None and (root.resolved is None) != (todo.status == "open"):
        resolved = None if todo.status == "open" else utcnow()
        for c in [
            root,
            *session.exec(
                select(ProjectComment).where(
                    ProjectComment.parent_id == root.id
                )
            ).all(),
        ]:
            c.resolved = resolved
            session.add(c)
    if user is None:
        return
    body = {
        "state": "open" if todo.status == "open" else "closed",
        # A comment's issue is written by its thread
        **(
            {}
            if todo.kind
            else {
                "title": todo.title or f"To-do #{todo.number}",
                "body": get_issue_body(todo, project),
            }
        ),
    }
    url = f"/repos/{upstream}/issues/{todo.issue_number}"
    try:
        token = _github_token_for_repo(session, user, upstream)
        resp = (
            github.call_api("PATCH", url, token, json=body) if token else None
        )
        # Whoever the hub lets close a to-do may not be able to change its
        # issue on GitHub themselves, e.g., an assignee, so the App does
        if resp is not None and resp.status_code in (403, 404):
            owner_name, repo_name = upstream.split("/", 1)
            resp = github.call_api(
                "PATCH",
                url,
                github.get_app_installation_token(owner_name, repo_name),
                json=body,
            )
    except (HTTPException, github.GitHubAppNotConfigured):
        resp = None
    if (resp is None or not resp.ok) and strict:
        raise HTTPException(502, "Couldn't update its issue on GitHub")


@router.post("/projects/{owner_name}/{project_name}/todos")
def post_project_todo(
    owner_name: str,
    project_name: str,
    req: TodoPost,
    session: SessionDep,
    current_user: CurrentUser,
) -> TodoCreated:
    """Make a todo, for oneself, someone else, or anyone with a link,
    granting what doing it needs, and notifying and emailing whoever it's
    for.

    Someone who can't write to the project only asks its writers, granting
    nothing, e.g., a writer asking for another fit.
    """
    project = get_project(owner_name, project_name, session, current_user)
    writer = project.current_user_can_write
    assigning = bool(
        req.assignee_account_name or req.assignee_email or req.assign_self
    )
    if not writer and (assigning or req.grant or req.link):
        raise HTTPException(403, "Only writers assign or grant")
    # Nor where the project takes nothing from its readers
    if (
        not writer
        and project.public_collab == "off"
        and get_user_access_for_path(session, project, current_user).action
        is None
    ):
        raise HTTPException(403, "Project not open to requests")
    parent = get_parent(session, project, req.parent_number)
    target_path = normalize_target_path(req.target_path)
    # Who it's for, if a Calkit user, by account name, or an email they're
    # known to have
    assignee: User | None = None
    if req.assignee_account_name:
        account = session.exec(
            select(Account).where(Account.name == req.assignee_account_name)
        ).first()
        if account is None or account.user is None:
            raise HTTPException(404, f"No user {req.assignee_account_name}")
        assignee = account.user
    elif req.assignee_email:
        assignee = session.exec(
            select(User).where(
                func.lower(User.email) == str(req.assignee_email).lower()
            )
        ).first()
        if assignee is not None and not assignee.email_verified:
            assignee = None
    elif req.assign_self:
        assignee = current_user
    assignee_email = (
        str(req.assignee_email)
        if req.assignee_email and not assignee
        else None
    )
    personal = assignee_email is not None
    if personal and req.link:
        raise HTTPException(400, "Link is for anyone or assignee, not both")
    # What doing it needs, on its target, or what encloses it, e.g., a
    # section's document, which someone without an account needs at least
    # to view through their link
    action = req.grant or ("view" if personal else None)
    grant: PartAccessPost | None = None
    if action is not None:
        grant = PartAccessPost(
            target_kind="path"
            if req.target_kind == "path"
            else ("document" if target_path else "project"),
            target_path=target_path,
            action=action,
            # By default for someone emailed their own link by an admin,
            # as only admins trust comments from someone not signed in
            trusted=req.trusted
            if req.trusted is not None
            else personal
            and not req.in_fork
            and project.current_user_is_admin,
            in_fork=req.in_fork,
        )
    # Someone who can't read a private project reads it once they have
    # access to part of it
    assignee_project = (
        get_project_with_access(session, project.root, assignee)
        if assignee is not None
        else None
    )
    assignee_reads = (
        assignee_project is not None
        and assignee_project.current_user_access is not None
    )
    assignee_writes = (
        assignee_project is not None
        and assignee_project.current_user_can_write
    )
    if assignee_project is not None:
        # The request's project's access was replaced by the assignee's
        project = get_project(owner_name, project_name, session, current_user)
    # A personal link is for whoever was emailed it, signed in or not,
    # unless their suggestions go in a fork, which is their account's
    link_identity: Identity = (
        "account"
        if req.in_fork and (personal or req.link_identity == "anyone")
        else "anyone"
        if personal
        else req.link_identity
    )
    if personal:
        check_email_limit(session, current_user)
    # A link gives its access to whoever has it, whatever the assignee's
    makes_link = bool(req.link or personal)
    if grant is not None and (makes_link or not assignee_writes):
        check_grantable(
            project, [grant], None, link_identity if makes_link else None
        )
    if (
        assignee is not None
        and not assignee_reads
        and not project.current_user_is_admin
    ):
        raise HTTPException(403, "Only admins can grant access")
    if req.link and grant is None:
        raise HTTPException(400, "Access needed for link")
    todo = Todo(
        project_id=project.id,
        number=0,
        title=req.title,
        body=req.body,
        due=req.due,
        target_kind=req.target_kind,
        target_path=target_path,
        target_key=req.target_key,
        parent_id=parent.id if parent else None,
        created_by_user_id=current_user.id,
        assignee_user_id=assignee.id if assignee else None,
        assignee_email=assignee_email,
        # Asked of someone else, it's ready for them; a note to oneself, or
        # the writers, waits in the backlog
        stage="ready"
        if assignee_email
        or req.link
        or (assignee is not None and assignee.id != current_user.id)
        else "backlog",
    )
    todo = add_todo(session, todo)
    # Granted, through a link, or to the assignee, who also reads a
    # private project
    token = None
    expires = (
        utcnow() + timedelta(days=req.expires_days or LINK_DAYS)
        if req.link or personal or req.expires_days
        else None
    )
    if grant is not None and (req.link or personal):
        _, token = make_link(
            session,
            project,
            current_user,
            part_access=[grant],
            identity=link_identity,
            recipient_name=req.assignee_name if personal else None,
            recipient_email=assignee_email,
            expires=expires,
            todo_id=todo.id,
        )
    elif grant is not None and assignee is not None and not assignee_writes:
        session.add(
            ProjectPartAccess(
                project_id=project.id,
                target_kind=grant.target_kind,
                target_path=grant.target_path,
                action=grant.action,
                trusted=grant.trusted,
                in_fork=grant.in_fork,
                user_id=assignee.id,
                todo_id=todo.id,
                granted_by_user_id=current_user.id,
                expires=expires,
            )
        )
    if assignee is not None and not assignee_reads:
        # They may have a row with no role, e.g., only what GitHub gives
        # them there, or one since taken away
        reads = session.exec(
            select(UserProjectAccess).where(
                UserProjectAccess.user_id == assignee.id,
                UserProjectAccess.project_id == project.root.id,
            )
        ).first() or UserProjectAccess(
            user_id=assignee.id, project_id=project.root.id
        )
        if reads.role_id is None:
            reads.role_id = ROLE_IDS["read"]
            reads.invited_by_user_id = current_user.id
        session.add(reads)
    # A writer's plain one is in the repo's issues too; a request's access
    # and link are only here
    if writer and grant is None and not req.link:
        add_issue(session, project, current_user, todo)
    requester = current_user.full_name or current_user.account.name
    notified = False
    if assignee is not None and assignee.id != current_user.id:
        notify(
            session,
            assignee.id,
            project,
            f"{requester} asked you to: {req.title}",
            f"/{project.owner_account.name}/{project.address}"
            f"/todo?todo={todo.number}",
        )
        notified = True
    session.commit()
    session.refresh(todo)
    emailed = False
    email_to = assignee_email or (
        assignee.email
        if assignee is not None and assignee.id != current_user.id
        else None
    )
    if req.send_email and email_to:
        emailed = send_todo_email(
            email_to,
            project_name=project.address,
            requester=requester,
            title=req.title,
            message=req.body,
            due=req.due,
            link=get_url(token)
            if token
            else get_frontend_url(project, todo.number),
        )
    mixpanel.user_created_todo(
        current_user,
        project,
        assignee="email"
        if assignee_email
        else "link"
        if req.link
        else "writers"
        if assignee is None
        else "self"
        if current_user is not None and assignee.id == current_user.id
        else "user",
        grant=grant.action if grant is not None else None,
        target_kind=todo.target_kind,
        emailed=emailed,
    )
    out = to_public(session, todo, current_user)
    if token is not None:
        out.link_url = get_url(token)
    return TodoCreated(**out.model_dump(), emailed=emailed, notified=notified)


@router.get("/projects/{owner_name}/{project_name}/todos")
def get_project_todos(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
    status: Literal["open", "closed", "all"] = "open",
    kind: Literal["comment", "suggestion", "plain"] | None = None,
    doc_path: str | None = None,
    parent_number: int | None = None,
    mine: bool = False,
    secret: str | None = SecretHeader,
) -> list[TodoPublic]:
    """A project's todos, as anyone who can read it sees them, or the
    user's own, latest first, picking up its pull requests made elsewhere,
    and those merged or closed since, for its writers.
    """
    from app.api.routes.projects import suggestions

    project = get_project(owner_name, project_name, session, current_user)
    if (
        project.current_user_can_write
        and current_user is not None
        and kind in (None, "suggestion")
        and status != "closed"
    ):
        suggestions.import_pull_requests(session, project, current_user)
    if (
        project.current_user_can_write
        and current_user is not None
        and kind in (None, "plain")
        and not mine
    ):
        import_issues(session, project, current_user)
    query = select(Todo).where(Todo.project_id == project.id)
    if status == "open":
        query = query.where(Todo.status == "open")
    elif status == "closed":
        query = query.where(Todo.status != "open")
    if kind == "plain":
        query = query.where(col(Todo.kind).is_(None))
    elif kind is not None:
        query = query.where(Todo.kind == kind)
    if doc_path is not None:
        query = query.where(Todo.doc_path == doc_path)
    if parent_number is not None:
        parent = get_todo(session, project, parent_number)
        query = query.where(Todo.parent_id == parent.id)
    if mine:
        clauses = []
        if current_user is not None:
            clauses.append(col(Todo.created_by_user_id) == current_user.id)
        if secret:
            clauses.append(col(Todo.secret_hash) == hash_refresh_token(secret))
        link = get_current_link(session)
        if link is not None and link.recipient_name:
            clauses.append(col(Todo.link_id) == link.id)
        if not clauses:
            return []
        query = query.where(or_(*clauses))
    todos = session.exec(
        query.order_by(col(Todo.updated).desc()).limit(500)
    ).all()
    for t in todos:
        if t.kind == "suggestion":
            suggestions.refresh_status(session, project, current_user, t)
    return to_public_list(
        session,
        [
            t
            for t in todos
            if can_see(project, t, current_user, secret)
            # Leaving out those that finished just now, or started again
            and (status == "all" or (t.status == "open") == (status == "open"))
        ],
        current_user,
        secret,
        projects={project.id: project},
    )


@router.get("/user/todos")
def get_user_todos(
    session: SessionDep,
    current_user: CurrentUser,
    view: Literal["for-you", "sent", "all"] = "for-you",
    status: Literal["open", "closed", "all"] = "open",
) -> list[TodoPublic]:
    """Todos across projects: for the user, i.e., theirs to do, or
    answering theirs, or what they sent others, with what came back, soonest
    due first, then the latest.
    """
    # Someone sent a to-do by email has it once they've verified it
    if current_user.email_verified:
        for t in session.exec(
            select(Todo).where(
                col(Todo.assignee_user_id).is_(None),
                func.lower(Todo.assignee_email) == current_user.email.lower(),
            )
        ).all():
            t.assignee_user_id = current_user.id
            session.add(t)
        session.commit()
    sent_by_link = select(ProjectAccessLink.todo_id).where(
        col(ProjectAccessLink.todo_id).is_not(None)
    )
    to_writers = and_(
        col(Todo.assignee_user_id).is_(None),
        col(Todo.assignee_email).is_(None),
        col(Todo.id).not_in(sent_by_link),
        col(Todo.project_id).in_(
            select(Project.id).where(get_writable_clause(current_user))
        ),
    )
    assigned = and_(
        or_(Todo.assignee_user_id == current_user.id, to_writers),
        # Not drafts, which aren't anyone's to review yet
        or_(
            col(Todo.suggestion_state).is_(None),
            col(Todo.suggestion_state) != "draft",
        ),
    )
    # Open ones whose turn it is, and closed ones that were theirs
    open_turn = and_(
        Todo.status == "open",
        or_(
            and_(Todo.waiting_on == "assignee", assigned),
            and_(
                Todo.waiting_on == "creator",
                Todo.created_by_user_id == current_user.id,
            ),
        ),
    )
    closed_theirs = and_(Todo.status != "open", assigned)
    for_you = (
        open_turn
        if status == "open"
        else closed_theirs
        if status == "closed"
        else or_(open_turn, closed_theirs)
    )
    sent = and_(
        Todo.created_by_user_id == current_user.id,
        or_(
            col(Todo.assignee_user_id).is_(None),
            Todo.assignee_user_id != current_user.id,
        ),
    )
    query = select(Todo)
    if view == "for-you":
        query = query.where(for_you)
    elif view == "sent":
        query = query.where(sent)
    else:
        query = query.where(or_(for_you, sent))
    if status == "open":
        query = query.where(Todo.status == "open")
    elif status == "closed":
        query = query.where(Todo.status != "open")
    todos = session.exec(
        query.order_by(col(Todo.updated).desc()).limit(500)
    ).all()
    # Each project with the user's access, which decides what they see
    projects: dict[uuid.UUID, Project] = {}
    visible = []
    for t in todos:
        if t.project_id not in projects:
            projects[t.project_id] = get_project_with_access(
                session, t.project, current_user
            )
        project = projects[t.project_id]
        if project.current_user_access is None and t.assignee_user_id != (
            current_user.id
        ):
            continue
        if can_see(project, t, current_user, None):
            visible.append(t)
    far = datetime.max

    def get_sort_key(t: Todo) -> tuple[datetime, float]:
        return (t.due or far, -t.updated.timestamp())

    visible.sort(key=get_sort_key)
    return to_public_list(session, visible, current_user, projects=projects)


@router.get("/projects/{owner_name}/{project_name}/todos/{number}")
def get_project_todo(
    owner_name: str,
    project_name: str,
    number: int,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> TodoPublic:
    project = get_project(owner_name, project_name, session, current_user)
    todo = get_todo(session, project, number)
    if not can_see(project, todo, current_user, secret):
        raise HTTPException(404, "To-do not found")
    if todo.kind == "suggestion":
        from app.api.routes.projects import suggestions

        suggestions.refresh_status(session, project, current_user, todo)
    return to_public(session, todo, current_user, secret)


@router.patch("/projects/{owner_name}/{project_name}/todos/{number}")
def patch_project_todo(
    owner_name: str,
    project_name: str,
    number: int,
    req: TodoPatch,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> TodoPublic:
    """Change a todo, e.g., mark it done, for whoever made it, whoever it's
    for, or the project's writers, who reject a pending comment by
    dismissing it, and alone reassign one.
    """
    project = get_project(owner_name, project_name, session, current_user)
    todo = get_todo(session, project, number)
    if not can_see(project, todo, current_user, secret):
        raise HTTPException(404, "To-do not found")
    writer = project.current_user_can_write
    mine = is_mine(todo, current_user, secret)
    assigned = is_assignee(session, project, todo, current_user)
    if not (writer or mine or assigned):
        raise HTTPException(403, "Not yours to change")
    if req.title is not None or req.body is not None:
        if not (writer or mine):
            raise HTTPException(403, "Only its maker or writers can edit it")
        if req.title is not None:
            todo.title = req.title
        if req.body is not None:
            todo.body = req.body
    if req.due is not None or req.clear_due:
        todo.due = None if req.clear_due else req.due
    if req.assignee_account_name is not None or req.unassign:
        if not writer:
            raise HTTPException(403, "Only writers reassign")
        if req.unassign:
            todo.assignee_user_id = None
        else:
            account = session.exec(
                select(Account).where(
                    Account.name == req.assignee_account_name
                )
            ).first()
            if account is None or account.user is None:
                raise HTTPException(
                    404, f"No user {req.assignee_account_name}"
                )
            target = get_project_with_access(session, project, account.user)
            if target.current_user_access is None:
                raise HTTPException(409, "They can't read the project")
            project = get_project(
                owner_name, project_name, session, current_user
            )
            todo.assignee_user_id = account.user.id
        todo.assignee_email = None
        todo.waiting_on = "assignee"
    if req.lane is not None:
        # A comment or suggestion is closed where it's dealt with, e.g., by
        # merging it
        if todo.kind and (req.lane == "done") != (todo.status != "open"):
            raise HTTPException(
                409, "Closed where it's dealt with, e.g., by merging"
            )
        req.status = "done" if req.lane == "done" else "open"
        if req.lane == "awaiting":
            req.waiting_on = "creator"
        elif req.lane != "done":
            req.waiting_on = "assignee"
            todo.stage = req.lane
    if req.waiting_on is not None:
        todo.waiting_on = req.waiting_on
    closing = False
    if req.status is not None:
        # What's pending is accepted into the source, and a suggestion's
        # state follows its pull request
        if todo.comment_state == "pending" and req.status == "done":
            raise HTTPException(409, "Accept comment to put it in source")
        if todo.comment_state == "pending" and req.status == "dismissed":
            if not writer:
                raise HTTPException(403, "Only writers reject; delete instead")
            todo.comment_state = "rejected"
        if todo.suggestion_state == "submitted" and req.status == "done":
            raise HTTPException(409, "Merge it instead")
        if todo.suggestion_state == "submitted" and req.status == "dismissed":
            from app.api.routes.projects import suggestions

            suggestions.close_pull_request(
                session, project, current_user, todo
            )
        if todo.suggestion_state == "draft" and req.status == "dismissed":
            todo.suggestion_state = "closed"
        closing = req.status != todo.status
        set_status(todo, req.status)
    # Its issue on GitHub follows, which must work to close or reopen it
    sync_issue(session, project, current_user, todo, strict=closing)
    todo.updated = utcnow()
    session.add(todo)
    session.commit()
    session.refresh(todo)
    mixpanel.user_updated_todo(
        current_user,
        project,
        kind=todo.kind,
        fields=sorted(req.model_fields_set),
        status=todo.status,
        stage=todo.stage,
    )
    return to_public(session, todo, current_user, secret)


@router.delete("/projects/{owner_name}/{project_name}/todos/{number}")
def delete_project_todo(
    owner_name: str,
    project_name: str,
    number: int,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> None:
    """Withdraw a comment of one's own still pending on the hub, so it's
    never in the project's history, or delete a todo with nothing in the
    project yet, for whoever made it or an admin."""
    project = get_project(owner_name, project_name, session, current_user)
    todo = get_todo(session, project, number)
    if not can_see(project, todo, current_user, secret):
        raise HTTPException(404, "To-do not found")
    if not (
        is_mine(todo, current_user, secret) or project.current_user_is_admin
    ):
        raise HTTPException(403, "Not yours to delete")
    if todo.comment_state == "in_source" or todo.suggestion_state in (
        "submitted",
        "merged",
    ):
        raise HTTPException(409, "In project already; dismiss instead")
    # Its issue is closed, or it'd be read back as a new to-do
    if todo.issue_number and todo.status == "open":
        todo.status = "dismissed"
        sync_issue(session, project, current_user, todo, strict=True)
    # The link it was sent through gave access for it alone
    for link in get_links(session, [todo.id]).get(todo.id, []):
        revoke_link(session, link)
    session.delete(todo)
    session.commit()


def get_reply_author(reply: TodoReply) -> str:
    if reply.user is not None:
        return get_user_name(reply.user)
    if reply.link is not None and reply.link.recipient_name:
        return reply.link.recipient_name
    return f"{reply.guest_name or 'Someone with link'} (not signed in)"


@router.get("/projects/{owner_name}/{project_name}/todos/{number}/replies")
def get_project_todo_replies(
    owner_name: str,
    project_name: str,
    number: int,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> list[TodoReplyPublic]:
    """A todo's conversation, oldest first."""
    project = get_project(owner_name, project_name, session, current_user)
    todo = get_todo(session, project, number)
    if not can_see(project, todo, current_user, secret):
        raise HTTPException(404, "To-do not found")
    replies = session.exec(
        select(TodoReply)
        .where(TodoReply.todo_id == todo.id)
        .order_by(col(TodoReply.created))
    ).all()
    public = [
        TodoReplyPublic(
            id=r.id,
            author=get_reply_author(r),
            account_name=r.user.account.name if r.user else None,
            body=r.body,
            created=r.created,
        )
        for r in replies
    ]
    # With those made on its GitHub issue, e.g., from a figure's comments
    upstream = project.github_repo
    if not todo.issue_number or not upstream or current_user is None:
        return public
    try:
        token = _github_token_for_repo(session, current_user, upstream)
        resp = (
            github.call_api(
                "GET",
                f"/repos/{upstream}/issues/{todo.issue_number}/comments",
                token,
                params={"per_page": 100},
            )
            if token
            else None
        )
    except HTTPException:
        resp = None
    if resp is None or not resp.ok:
        return public
    mirrored = {r.issue_comment_id for r in replies}
    for comment in resp.json():
        if comment.get("id") in mirrored:
            continue
        login = (comment.get("user") or {}).get("login") or ""
        author = (
            users.get_user_by_github_username(
                session=session, github_username=login
            )
            if login
            else None
        )
        try:
            created = datetime.fromisoformat(
                str(comment.get("created_at")).replace("Z", "+00:00")
            ).replace(tzinfo=None)
        except ValueError:
            continue
        public.append(
            TodoReplyPublic(
                id=uuid.uuid5(uuid.NAMESPACE_URL, str(comment.get("url"))),
                author=get_user_name(author) if author else login or "GitHub",
                account_name=author.account.name if author else None,
                body=str(comment.get("body") or ""),
                created=created,
            )
        )
    return sorted(public, key=lambda r: r.created)


def get_issue_thread(
    session: Session, project: Project, todo: Todo
) -> ProjectComment | None:
    """The comment a to-do's GitHub issue was made from, e.g., one on a
    figure, if it's still kept on the hub."""
    if not todo.issue_number or not project.github_repo:
        return None
    return session.exec(
        select(ProjectComment).where(
            ProjectComment.project_id == project.id,
            ProjectComment.external_url
            == f"https://github.com/{project.github_repo}/issues/"
            f"{todo.issue_number}",
            col(ProjectComment.parent_id).is_(None),
            col(ProjectComment.moved_to_source).is_(None),
        )
    ).first()


def add_issue_comment(
    session: Session, project: Project, user: User, todo: Todo, body: str
) -> int | None:
    """Post a reply to the GitHub issue a to-do is mirrored to, and to the
    thread the issue was made from, e.g., a figure's comment, returning the
    comment's ID on GitHub.

    Only for the project's writers, since someone without a GitHub account
    posts as Calkit's App.
    """
    upstream = project.github_repo
    if (
        not todo.issue_number
        or not upstream
        or not project.current_user_can_write
    ):
        return None
    root = get_issue_thread(session, project, todo)
    if root is not None:
        session.add(
            ProjectComment(
                project_id=project.id,
                artifact_path=root.artifact_path,
                artifact_type=root.artifact_type,
                comment=body,
                user_id=user.id,
                parent_id=root.id,
            )
        )
    try:
        token = _github_token_for_repo(session, user, upstream)
        resp = (
            github.call_api(
                "POST",
                f"/repos/{upstream}/issues/{todo.issue_number}/comments",
                token,
                json={"body": f"{_make_github_authorship_prefix(user)}{body}"},
            )
            if token
            else None
        )
    except HTTPException:
        resp = None
    if resp is None or not resp.ok:
        logger.warning("Reply not posted to GitHub issue in %s", upstream)
        return None
    comment_id = resp.json().get("id")
    return int(comment_id) if comment_id else None


@router.post("/projects/{owner_name}/{project_name}/todos/{number}/replies")
def post_project_todo_reply(
    owner_name: str,
    project_name: str,
    number: int,
    req: TodoReplyPost,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> TodoReplyPublic | None:
    """Reply to a todo, passing the turn from whoever it's waiting on to
    the other, close it, for whoever can, or both.

    Anyone signed in who can read the project replies, as on a GitHub
    issue, and whoever was sent it through a link, or made it without an
    account. A writer's reply goes to the GitHub issue it's mirrored to,
    too.
    """
    project = get_project(owner_name, project_name, session, current_user)
    todo = get_todo(session, project, number)
    if not can_see(project, todo, current_user, secret):
        raise HTTPException(404, "To-do not found")
    mine = is_mine(todo, current_user, secret)
    link = get_current_link(session) if current_user is None else None
    holder = is_link_holder(session, todo, current_user)
    if current_user is None and not (mine or holder):
        raise HTTPException(403, "Sign in to reply")
    if req.body is None and req.status is None:
        raise HTTPException(422, "Nothing to reply")
    if req.body is None:
        pass
    elif mine:
        todo.waiting_on = "assignee"
    elif is_assignee(session, project, todo, current_user):
        todo.waiting_on = "creator"
    if req.status is not None:
        if not (
            mine
            or project.current_user_can_write
            or holder
            or (is_assignee(session, project, todo, current_user))
        ):
            raise HTTPException(403, "Not yours to close")
        if todo.kind is not None:
            raise HTTPException(409, "Close it from its comment or suggestion")
        changed = req.status != todo.status
        set_status(todo, req.status)
        if changed:
            sync_issue(session, project, current_user, todo, strict=True)
    todo.updated = utcnow()
    session.add(todo)
    if req.body is None:
        session.commit()
        return None
    reply = TodoReply(
        todo_id=todo.id,
        user_id=current_user.id if current_user else None,
        link_id=link.id if link is not None and holder else None,
        guest_name=todo.guest_name if current_user is None and mine else None,
        body=req.body,
        issue_comment_id=add_issue_comment(
            session, project, current_user, todo, req.body
        )
        if current_user is not None
        else None,
    )
    session.add(reply)
    # So its author can be read from it
    session.flush()
    # Whoever's turn it is now hears of it
    to_user = (
        todo.created_by_user_id
        if todo.waiting_on == "creator"
        else todo.assignee_user_id
    )
    if to_user is not None and (
        current_user is None or to_user != current_user.id
    ):
        notify(
            session,
            to_user,
            project,
            f"{get_reply_author(reply) if reply.user or reply.link else 'Someone'}"
            f" replied: {todo.title or f'#{todo.number}'}",
            f"/{project.owner_account.name}/{project.address}"
            f"/todo?todo={todo.number}",
        )
    session.commit()
    session.refresh(reply)
    mixpanel.user_replied_to_todo(current_user, project, kind=todo.kind)
    return TodoReplyPublic(
        id=reply.id,
        author=get_reply_author(reply),
        account_name=reply.user.account.name if reply.user else None,
        body=reply.body,
        created=reply.created,
    )


@router.post("/projects/{owner_name}/{project_name}/todos/{number}/reminder")
def post_project_todo_reminder(
    owner_name: str,
    project_name: str,
    number: int,
    session: SessionDep,
    current_user: CurrentUser,
) -> TodoPublic:
    """Remind whoever a todo is for, by email and notification, for whoever
    made it or the project's writers, once a day at most."""
    project = get_project(owner_name, project_name, session, current_user)
    todo = get_todo(session, project, number)
    if not (
        todo.created_by_user_id == current_user.id
        or project.current_user_can_write
    ):
        raise HTTPException(403, "Only its maker or writers remind")
    if todo.status != "open":
        raise HTTPException(409, f"To-do {todo.status}")
    if todo.reminded and todo.reminded > utcnow() - timedelta(days=1):
        raise HTTPException(429, "Reminded today already")
    requester = current_user.full_name or current_user.account.name
    title = todo.title or f"#{todo.number}"
    email_to = None
    url = get_frontend_url(project, todo.number)
    if todo.assignee is not None:
        email_to = todo.assignee.email
        notify(
            session,
            todo.assignee.id,
            project,
            f"{requester} reminded you: {title}",
            f"/{project.owner_account.name}/{project.address}"
            f"/todo?todo={todo.number}",
        )
    else:
        email_to = todo.assignee_email
        # Someone sent a personal link gets it again
        for link in get_links(session, [todo.id]).get(todo.id, []):
            if link.recipient_email and link.token_encrypted:
                email_to = email_to or link.recipient_email
                try:
                    url = get_url(decrypt_secret(link.token_encrypted))
                except ValueError:
                    pass
    if email_to is None and todo.assignee is None:
        raise HTTPException(409, "No one to remind")
    if email_to:
        send_todo_email(
            email_to,
            project_name=project.address,
            requester=requester,
            title=title,
            message=todo.body,
            due=todo.due,
            link=url,
            reminder=True,
        )
    todo.reminded = utcnow()
    session.add(todo)
    session.commit()
    session.refresh(todo)
    return to_public(session, todo, current_user)
