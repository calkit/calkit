"""Access to parts of projects, e.g., to comment on a document, and secret
links that give it, or a role on a whole project, e.g., an invitation to
collaborate.

Access to a part is granted to a user, or to whoever has a link, when a
todo asking for that work is sent, so it's checked on every use, and
revoking a link or letting it expire stops it. A link made for one person
keeps their name and email, so they needn't sign in or say who they are,
and what they send is trusted, since whoever made the link vouched for
them.

A link's token is after the "#" in its URL, and the frontend sends it in a
header, so it's in no server's logs.
"""

import logging
import posixpath
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlmodel import Session, col, func, or_, select

import app.projects
from app import messaging, mixpanel
from app.api.deps import CurrentUser, CurrentUserOptional, SessionDep
from app.config import settings
from app.core import utcnow
from app.models import (
    Notification,
    Project,
    ProjectAccessLink,
    ProjectPartAccess,
    Todo,
    User,
    UserProjectAccess,
)
from app.models.core import ROLE_IDS, ROLE_NAMES
from app.security import (
    decrypt_secret,
    encrypt_secret,
    generate_refresh_token,
    hash_refresh_token,
)

logger = logging.getLogger(__name__)

router = APIRouter()

Action = Literal["view", "comment", "suggest", "edit"]
Identity = Literal["anyone", "account", "verified"]
# Each action allows those before it
ACTIONS: list[Action] = ["view", "comment", "suggest", "edit"]

# How long a link that lets its holder change something lasts unless said
# otherwise. One never lasts forever, since what's saved through it is
# committed in the project's repo, where it can start the project's CI, so
# one that leaks stops working without anyone noticing it had.
LINK_DAYS = 30
# Links one user can make for email addresses in a day
MAX_EMAILED_LINKS_PER_DAY = 50

# A link's token, sent in a header, as opposed to its URL
TokenHeader = Header(alias="X-Access-Link-Token")


class PartAccessPost(BaseModel):
    target_kind: Literal["project", "document", "path"] = "document"
    target_path: str | None = Field(default=None, max_length=1024)
    action: Action = "comment"
    trusted: bool = False
    # Whether what they suggest goes in a fork of their own, which needs
    # them signed in with GitHub
    in_fork: bool = False


class PartAccessPublic(PartAccessPost):
    id: uuid.UUID
    account_name: str | None = None
    link_id: uuid.UUID | None = None
    todo_number: int | None = None
    expires: datetime | None = None
    created: datetime


class AccessLinkPost(BaseModel):
    # The role it grants on the whole project once used, or the parts it
    # gives access to
    role: Literal["read", "write"] | None = None
    part_access: list[PartAccessPost] = Field(default=[], max_length=20)
    identity: Identity = "account"
    recipient_name: str | None = Field(default=None, max_length=255)
    recipient_email: EmailStr | None = None
    # Whether to email it to its recipient
    send_email: bool = True
    expires_days: int | None = Field(default=None, ge=1, le=365)
    max_uses: int | None = Field(default=None, ge=1)


class AccessLinkPublic(BaseModel):
    id: uuid.UUID
    owner_name: str
    project_name: str
    role: str | None = None
    part_access: list[PartAccessPublic] = []
    identity: Identity
    recipient_name: str | None = None
    recipient_email: str | None = None
    todo_number: int | None = None
    expires: datetime | None = None
    max_uses: int | None = None
    use_count: int = 0
    revoked: bool = False
    created_by: str | None = None
    created: datetime
    # For whoever can copy it again
    url: str | None = None


class AccessLinkCreated(AccessLinkPublic):
    emailed: bool = False


class AccessLinkPatch(BaseModel):
    revoked: bool | None = None


class AccessLinkCurrent(AccessLinkPublic):
    """What a link gives, for whoever has it."""

    is_public: bool
    todo_title: str | None = None
    todo_body: str | None = None
    todo_due: datetime | None = None
    todo_target_kind: str | None = None
    todo_target_path: str | None = None
    todo_target_key: str | None = None
    # Why the viewer can't use it, if they can't
    problem: str | None = None
    # Whether using it needs the viewer to sign in first
    needs_sign_in: bool = False


class Access(BaseModel):
    """What a user, or whoever has the request's link, can do on part of a
    project, and through what."""

    action: Action | None = None
    # Whether comments go straight into the source
    trusted: bool = False
    via: Literal["writer", "grant", "link", "public"] | None = None
    # Whether what's granted says suggestions go in the suggester's fork
    fork: bool = False
    link: ProjectAccessLink | None = None
    # Why they can't, if they can't
    problem: str | None = None

    def allows(self, action: Action) -> bool:
        return self.action is not None and ACTIONS.index(
            self.action
        ) >= ACTIONS.index(action)

    def check(self, action: Action) -> None:
        """Raise a 403 saying why, unless it allows an action."""
        if not self.allows(action):
            raise HTTPException(403, self.problem or f"Can't {action} here")

    @property
    def in_fork(self) -> bool:
        """Whether suggestions go in the suggester's fork, as the public's
        do, and those of someone given access that says so, so the
        project's CI treats them as any outsider's."""
        return self.via == "public" or self.fork


def has_expired(expires: datetime | None) -> bool:
    return expires is not None and expires < utcnow()


def normalize_target_path(path: str | None) -> str | None:
    """A target's path as the project's files are named, e.g., from
    "/paper/paper.qmd", or a 400 for one outside it."""
    if not path or not path.strip():
        return None
    out = posixpath.normpath(path.strip()).strip("/")
    if out in ("", "."):
        return None
    if out.split("/")[0] == "..":
        raise HTTPException(400, "Path outside project")
    return out


def get_link_by_token(
    session: Session, token: str, lock: bool = False
) -> ProjectAccessLink:
    query = select(ProjectAccessLink).where(
        ProjectAccessLink.token_hash == hash_refresh_token(token)
    )
    link = session.exec(query.with_for_update() if lock else query).first()
    if link is None:
        raise HTTPException(404, "Link not found")
    return link


def get_link_problem(link: ProjectAccessLink, user: User | None) -> str | None:
    """Why a user can't use a link, if they can't."""
    if link.revoked:
        return "Link revoked"
    if has_expired(link.expires):
        return "Link expired"
    if link.identity != "anyone" and user is None:
        return "Sign in to continue"
    if (
        link.identity == "verified"
        and user is not None
        and not (
            user.email_verified
            and user.email.lower() == (link.recipient_email or "").lower()
        )
    ):
        return "Link is for someone else"
    return None


def get_current_link(session: Session) -> ProjectAccessLink | None:
    """The link the request came with, if any."""
    token = app.projects.link_token.get()
    if not token:
        return None
    try:
        return get_link_by_token(session, token)
    except HTTPException:
        return None


def get_user_access_for_path(
    session: Session,
    project: Project,
    user: User | None,
    path: str | None = None,
) -> Access:
    """What a user, or whoever has the request's link, can do on a path in a
    project, whose ``current_user_access`` is the user's: everything for a
    writer, what's granted them or the link, or what the public can, for
    someone signed in with GitHub.
    """
    if project.current_user_can_write:
        return Access(action="edit", trusted=True, via="writer")
    best = Access()
    comments_trusted = False

    def consider(access: Access) -> None:
        nonlocal best, comments_trusted
        # Kept whatever else allows more, e.g., the public's suggestions
        if access.trusted and access.allows("comment"):
            comments_trusted = True
        rank = ACTIONS.index(access.action) if access.action else -1
        best_rank = ACTIONS.index(best.action) if best.action else -1
        # Of two alike, the one trusted more
        if rank > best_rank or (
            rank == best_rank
            and (access.trusted, not access.in_fork)
            > (best.trusted, not best.in_fork)
        ):
            best = access

    now = utcnow()
    if user is not None:
        grants = session.exec(
            select(ProjectPartAccess).where(
                ProjectPartAccess.project_id == project.id,
                ProjectPartAccess.user_id == user.id,
                or_(
                    col(ProjectPartAccess.expires).is_(None),
                    col(ProjectPartAccess.expires) > now,
                ),
            )
        ).all()
        for g in grants:
            if g.covers_path(path):
                consider(
                    Access(
                        action=g.action,
                        trusted=g.trusted,
                        via="grant",
                        fork=g.in_fork,
                    )
                )
    link = get_current_link(session)
    if link is not None and link.project_id == project.id:
        problem = get_link_problem(link, user)
        # Someone signed in uses one by keeping what it gives
        if (
            problem is None
            and user is not None
            and link.max_uses is not None
            and count_uses(session, link) >= link.max_uses
            and not has_used(session, link, user)
        ):
            problem = "Link used up"
        if problem is not None:
            best.problem = problem
        else:
            for g in link.part_access:
                if g.covers_path(path) and not has_expired(g.expires):
                    consider(
                        Access(
                            action=g.action,
                            trusted=g.trusted,
                            via="link",
                            fork=g.in_fork,
                            link=link,
                        )
                    )
    if (
        project.public_collab != "off"
        and user is not None
        and user.github_username
    ):
        consider(Access(action=project.public_collab, via="public"))
    if best.action is None and best.problem is None and user is None:
        best.problem = "Sign in to continue"
    best.trusted = comments_trusted
    return best


def get_link_url(
    link: ProjectAccessLink, user: User | None, project: Project
) -> str | None:
    """A link's URL, for whoever made it, or its project's admins, or
    writers for one granting nothing they can't do.

    ``None`` for anyone else, for a link that can't be used anymore
    (revoked or expired), and for one whose token wasn't kept or can't be
    decrypted, e.g., after the hub's key changed.
    """
    if (
        link.token_encrypted is None
        or user is None
        or link.revoked
        or has_expired(link.expires)
    ):
        return None
    if not (
        link.created_by_user_id == user.id
        or project.current_user_is_admin
        or (
            project.current_user_can_write
            and not needs_admin(
                project,
                link.part_access,
                link.role_id is not None,
                link.identity,
            )
        )
    ):
        return None
    try:
        token = decrypt_secret(link.token_encrypted)
    except ValueError:
        return None
    return get_url(token)


def get_url(token: str) -> str:
    return f"{settings.frontend_host.rstrip('/')}/links#{token}"


def get_todo_number(session: Session, todo_id: uuid.UUID | None) -> int | None:
    todo = session.get(Todo, todo_id) if todo_id else None
    return todo.number if todo else None


def to_part_public(
    session: Session, grant: ProjectPartAccess
) -> PartAccessPublic:
    user = session.get(User, grant.user_id) if grant.user_id else None
    return PartAccessPublic(
        id=grant.id,
        target_kind=grant.target_kind,
        target_path=grant.target_path,
        action=grant.action,
        trusted=grant.trusted,
        in_fork=grant.in_fork,
        account_name=user.account.name if user else None,
        link_id=grant.link_id,
        todo_number=get_todo_number(session, grant.todo_id),
        expires=grant.expires,
        created=grant.created,
    )


def to_link_public(
    session: Session,
    link: ProjectAccessLink,
    user: User | None,
    project: Project,
) -> AccessLinkPublic:
    role = None
    if link.role_id is not None:
        role = ROLE_NAMES[min(link.role_id, ROLE_IDS["write"])]
    show_email = user is not None and (
        project.current_user_can_write or link.created_by_user_id == user.id
    )
    return AccessLinkPublic(
        id=link.id,
        owner_name=link.project.owner_account.name,
        project_name=link.project.address,
        role=role,
        part_access=[to_part_public(session, g) for g in link.part_access],
        identity=link.identity,
        recipient_name=link.recipient_name,
        recipient_email=link.recipient_email if show_email else None,
        todo_number=get_todo_number(session, link.todo_id),
        expires=link.expires,
        max_uses=link.max_uses,
        use_count=link.use_count,
        revoked=link.revoked,
        created_by=link.created_by.account.name if link.created_by else None,
        created=link.created,
        url=get_link_url(link, user, project),
    )


def make_link(
    session: Session,
    project: Project,
    user: User,
    part_access: list[PartAccessPost],
    identity: Identity,
    role: str | None = None,
    recipient_name: str | None = None,
    recipient_email: str | None = None,
    expires: datetime | None = None,
    max_uses: int | None = None,
    todo_id: uuid.UUID | None = None,
) -> tuple[ProjectAccessLink, str]:
    """Add a link, unchecked, and its token, which is only ever shown now,
    and kept encrypted for whoever can copy it again."""
    token = generate_refresh_token()
    link = ProjectAccessLink(
        project_id=project.id,
        created_by_user_id=user.id,
        token_hash=hash_refresh_token(token),
        token_encrypted=encrypt_secret(token),
        identity=identity,
        # On one line, so it can't add trailers to commit messages
        recipient_name=" ".join(recipient_name.split())[:255] or None
        if recipient_name
        else None,
        recipient_email=recipient_email,
        role_id=ROLE_IDS[role] if role else None,
        todo_id=todo_id,
        expires=expires,
        max_uses=max_uses,
    )
    session.add(link)
    for g in part_access:
        session.add(
            ProjectPartAccess(
                project_id=project.id,
                target_kind=g.target_kind,
                target_path=normalize_target_path(g.target_path),
                action=g.action,
                trusted=g.trusted,
                in_fork=g.in_fork,
                link_id=link.id,
                todo_id=todo_id,
                granted_by_user_id=user.id,
                expires=expires,
            )
        )
    mixpanel.user_created_access_link(
        user,
        project,
        role=role,
        actions=sorted({g.action for g in part_access}),
        identity=identity,
        in_fork=any(g.in_fork for g in part_access),
        to_email=recipient_email is not None,
        for_todo=todo_id is not None,
    )
    return link, token


def needs_admin(
    project: Project,
    part_access: Sequence[PartAccessPost | ProjectPartAccess],
    role: bool,
    identity: Identity | None,
) -> bool:
    """Whether only an admin grants this: a role on the whole project, or
    edits, or, by a link (one with an ``identity``), reading a private
    project, suggestions outside a fork, which go on a branch in the
    project's repo, or comments from someone not signed in that go
    straight into its source.
    """
    return (
        role
        or any(g.action == "edit" for g in part_access)
        or (
            identity is not None
            and (
                not project.is_public
                or any(
                    g.action == "suggest" and not g.in_fork
                    for g in part_access
                )
                or (
                    identity == "anyone"
                    and any(
                        g.trusted and g.action != "view" for g in part_access
                    )
                )
            )
        )
    )


def check_grantable(
    project: Project,
    part_access: list[PartAccessPost],
    role: str | None,
    identity: Identity | None,
) -> None:
    """Raise a 403 or 400 unless the user can grant what's asked, some of
    which only admins do (see ``needs_admin``)."""
    for g in part_access:
        if g.target_kind != "project" and not normalize_target_path(
            g.target_path
        ):
            raise HTTPException(400, f"Path needed for {g.target_kind}")
    if (
        needs_admin(project, part_access, role is not None, identity)
        and not project.current_user_is_admin
    ):
        raise HTTPException(403, "Only admins can grant access")
    if not project.current_user_can_write:
        raise HTTPException(403, "Only writers can grant access")


def check_email_limit(session: Session, user: User) -> None:
    """Raise a 429 once a user has made a day's links for email addresses,
    since each sends mail from the hub to someone who never asked for it.
    """
    n_links = session.exec(
        select(func.count())
        .select_from(ProjectAccessLink)
        .where(
            ProjectAccessLink.created_by_user_id == user.id,
            col(ProjectAccessLink.recipient_email).is_not(None),
            ProjectAccessLink.created > utcnow() - timedelta(days=1),
        )
    ).one()
    if n_links >= MAX_EMAILED_LINKS_PER_DAY:
        raise HTTPException(429, "Too many emailed today")


def revoke_link(session: Session, link: ProjectAccessLink) -> None:
    """Stop a link, uncommitted, and what those signed in kept by using
    it: access to its parts, and reading a private project, which came with
    them, but not a role it was made to grant.
    """
    link.revoked = True
    link.updated = utcnow()
    session.add(link)
    for grant in session.exec(
        select(ProjectPartAccess).where(
            ProjectPartAccess.via_link_id == link.id
        )
    ).all():
        session.delete(grant)
    if link.role_id is not None:
        return
    for access in session.exec(
        select(UserProjectAccess).where(
            UserProjectAccess.link_id == link.id,
            UserProjectAccess.role_id == ROLE_IDS["read"],
        )
    ).all():
        access.role_id = None
        access.link_id = None
        session.add(access)


@router.post("/projects/{owner_name}/{project_name}/access-links")
def post_project_access_link(
    owner_name: str,
    project_name: str,
    req: AccessLinkPost,
    session: SessionDep,
    current_user: CurrentUser,
) -> AccessLinkCreated:
    """Make a link giving a role on the project, e.g., inviting someone to
    collaborate, or access to parts of it, emailing it to its recipient,
    if any."""
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    if req.role is None and not req.part_access:
        raise HTTPException(400, "Role or access needed")
    check_grantable(project, req.part_access, req.role, req.identity)
    if req.role is not None and project.superproject_id is not None:
        raise HTTPException(
            400,
            f"Add collaborators to {project.root.address}, which subprojects "
            "share",
        )
    if req.recipient_email:
        check_email_limit(session, current_user)
    if req.identity == "verified" and not req.recipient_email:
        raise HTTPException(400, "Email needed to verify")
    # A role is only granted to someone signed in, as a fork is theirs
    if req.role is not None and req.identity == "anyone":
        raise HTTPException(400, "Roles need sign-in")
    if req.identity == "anyone" and any(g.in_fork for g in req.part_access):
        raise HTTPException(400, "Forks need sign-in")
    link, token = make_link(
        session,
        project,
        current_user,
        part_access=req.part_access,
        identity=req.identity,
        role=req.role,
        recipient_name=req.recipient_name,
        recipient_email=str(req.recipient_email)
        if req.recipient_email
        else None,
        # Only one that just shows something may last until revoked
        expires=utcnow() + timedelta(days=req.expires_days or LINK_DAYS)
        if req.expires_days
        or req.role is not None
        or any(g.action != "view" for g in req.part_access)
        else None,
        max_uses=req.max_uses,
    )
    session.commit()
    session.refresh(link)
    url = get_url(token)
    emailed = False
    if req.send_email and req.recipient_email:
        requester = current_user.full_name or current_user.account.name
        title = (
            f"collaborate on {project.address}"
            if req.role
            else "view "
            + ", ".join(
                g.target_path or project.address for g in req.part_access
            )
        )
        emailed = send_todo_email(
            str(req.recipient_email),
            project_name=project.address,
            requester=requester,
            title=title,
            message=None,
            due=None,
            link=url,
            invitation=req.role is not None,
        )
    return AccessLinkCreated(
        **to_link_public(session, link, current_user, project).model_dump(),
        emailed=emailed,
    )


def send_todo_email(
    email_to: str,
    project_name: str,
    requester: str,
    title: str,
    message: str | None,
    due: datetime | None,
    link: str,
    invitation: bool = False,
    reminder: bool = False,
) -> bool:
    """Email someone a todo, or an invitation, saying whether it was sent,
    which is best-effort, since a link can be sent another way."""
    if not settings.emails_enabled:
        return False
    email_data = messaging.generate_todo_email(
        project_name=project_name,
        requester=requester,
        title=title,
        message=message,
        due=due,
        link=link,
        invitation=invitation,
        reminder=reminder,
    )
    try:
        messaging.send_email(
            email_to=email_to,
            subject=email_data.subject,
            html_content=email_data.html_content,
        )
        return True
    except Exception:
        logger.exception("Failed to send todo email")
        return False


def notify(
    session: Session,
    user_id: uuid.UUID,
    project: Project,
    message: str,
    link: str,
) -> None:
    session.add(
        Notification(
            user_id=user_id,
            project_id=project.id,
            message=message[:500],
            link=link,
        )
    )


@router.get("/projects/{owner_name}/{project_name}/access-links")
def get_project_access_links(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUser,
    revoked: bool = False,
) -> list[AccessLinkPublic]:
    """A project's links, for its writers, latest first."""
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    links = session.exec(
        select(ProjectAccessLink)
        .where(
            ProjectAccessLink.project_id == project.id,
            ProjectAccessLink.revoked == revoked,
        )
        .order_by(col(ProjectAccessLink.created).desc())
        .limit(200)
    ).all()
    return [to_link_public(session, lk, current_user, project) for lk in links]


@router.patch("/projects/{owner_name}/{project_name}/access-links/{link_id}")
def patch_project_access_link(
    owner_name: str,
    project_name: str,
    link_id: uuid.UUID,
    req: AccessLinkPatch,
    session: SessionDep,
    current_user: CurrentUser,
) -> AccessLinkPublic:
    """Revoke a link, for whoever made it or an admin, which stops what it
    gives, but not roles it granted when used."""
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    link = session.get(ProjectAccessLink, link_id)
    if link is None or link.project_id != project.id:
        raise HTTPException(404, "Link not found")
    if (
        link.created_by_user_id != current_user.id
        and not project.current_user_is_admin
    ):
        raise HTTPException(403, "Only its maker or admins can change it")
    if (
        req.revoked is False
        and link.revoked
        and not project.current_user_is_admin
    ):
        raise HTTPException(403, "Only admins can restore a link")
    if req.revoked:
        revoke_link(session, link)
    elif req.revoked is False:
        link.revoked = False
        link.updated = utcnow()
        session.add(link)
    session.commit()
    session.refresh(link)
    return to_link_public(session, link, current_user, project)


@router.get("/projects/{owner_name}/{project_name}/part-access")
def get_project_part_access(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUser,
) -> list[PartAccessPublic]:
    """Access to parts of a project granted to users, for its writers."""
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    grants = session.exec(
        select(ProjectPartAccess)
        .where(
            ProjectPartAccess.project_id == project.id,
            col(ProjectPartAccess.user_id).is_not(None),
        )
        .order_by(col(ProjectPartAccess.created).desc())
        .limit(500)
    ).all()
    return [to_part_public(session, g) for g in grants]


class AccessCurrent(BaseModel):
    """What the user, or whoever has the request's link, can do on a path
    in a project, and the todo they were sent, if any."""

    action: Action | None = None
    trusted: bool = False
    via: Literal["writer", "grant", "link", "public"] | None = None
    # Why they can't, if they can't
    problem: str | None = None
    # Whether what they make is credited to a link's recipient, rather than
    # a name they give
    personal: bool = False
    recipient_name: str | None = None
    todo_number: int | None = None
    todo_title: str | None = None
    todo_body: str | None = None
    todo_created_by: str | None = None


@router.get("/projects/{owner_name}/{project_name}/part-access/current")
def get_project_current_part_access(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
    path: str | None = None,
) -> AccessCurrent:
    """What the user, or whoever has the request's link, can do on a path
    in a project, e.g., to show a reviewer where to comment."""
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    access = get_user_access_for_path(
        session, project, current_user, normalize_target_path(path)
    )
    link = access.link or get_current_link(session)
    if link is not None and link.project_id != project.id:
        link = None
    # A link's to-do is about what it gives access to, not the whole project
    target_path = normalize_target_path(path)
    todo = (
        session.get(Todo, link.todo_id)
        if link
        and link.todo_id
        and any(g.covers_path(target_path) for g in link.part_access)
        else None
    )
    # Otherwise the latest still open granting the user access there
    if todo is None and current_user is not None and access.via == "grant":
        grants = session.exec(
            select(ProjectPartAccess)
            .where(
                ProjectPartAccess.project_id == project.id,
                ProjectPartAccess.user_id == current_user.id,
                col(ProjectPartAccess.todo_id).is_not(None),
            )
            .order_by(col(ProjectPartAccess.created).desc())
        ).all()
        for g in grants:
            t = session.get(Todo, g.todo_id)
            if (
                t is not None
                and t.status == "open"
                and g.covers_path(normalize_target_path(path))
            ):
                todo = t
                break
    creator = todo.created_by if todo else None
    return AccessCurrent(
        action=access.action,
        trusted=access.trusted,
        via=access.via,
        problem=access.problem,
        personal=current_user is None
        and link is not None
        and bool(link.recipient_name),
        recipient_name=link.recipient_name if link else None,
        todo_number=todo.number if todo else None,
        todo_title=todo.title if todo else None,
        todo_body=todo.body if todo else None,
        todo_created_by=(creator.full_name or creator.account.name)
        if creator
        else None,
    )


@router.delete(
    "/projects/{owner_name}/{project_name}/part-access/{part_access_id}"
)
def delete_project_part_access(
    owner_name: str,
    project_name: str,
    part_access_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUser,
) -> None:
    """Take back access to part of a project, for its admins, or whoever
    granted it."""
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    grant = session.get(ProjectPartAccess, part_access_id)
    if grant is None or grant.project_id != project.id:
        raise HTTPException(404, "Access not found")
    if (
        grant.granted_by_user_id != current_user.id
        and not project.current_user_is_admin
    ):
        raise HTTPException(403, "Only admins can take back access")
    session.delete(grant)
    session.commit()


def get_project_with_access(
    session: Session, project: Project, user: User | None
) -> Project:
    """A project with the user's access, which is none for someone sent a
    link to a private one they can't read yet."""
    try:
        return app.projects.get_project(
            session=session,
            owner_name=project.owner_account.name,
            project_name=project.address,
            current_user=user,
        )
    except HTTPException as e:
        if e.status_code not in (401, 403):
            raise
        project.current_user_access = None
        return project


def to_link_current(
    session: Session, link: ProjectAccessLink, user: User | None
) -> AccessLinkCurrent:
    project = get_project_with_access(session, link.project, user)
    todo = session.get(Todo, link.todo_id) if link.todo_id else None
    problem = get_link_problem(link, user)
    # A role, or a private project's parts, need an account to keep
    needs_sign_in = user is None and (
        link.identity != "anyone" or link.role_id is not None
    )
    public = to_link_public(session, link, user, project)
    # One that's revoked, expired, or someone else's says only that
    if (
        problem is not None
        and user is not None
        or link.revoked
        or (has_expired(link.expires))
    ):
        return AccessLinkCurrent(
            **public.model_dump(
                exclude={
                    "part_access",
                    "recipient_name",
                    "recipient_email",
                    "todo_number",
                }
            ),
            is_public=link.project.is_public,
            problem=problem,
            needs_sign_in=needs_sign_in,
        )
    return AccessLinkCurrent(
        **public.model_dump(),
        is_public=link.project.is_public,
        todo_title=todo.title if todo else None,
        todo_body=todo.body if todo else None,
        todo_due=todo.due if todo else None,
        todo_target_kind=todo.target_kind if todo else None,
        todo_target_path=todo.target_path if todo else None,
        todo_target_key=todo.target_key if todo else None,
        problem=problem,
        needs_sign_in=needs_sign_in,
    )


@router.get("/access-links/current")
def get_current_access_link(
    session: SessionDep,
    current_user: CurrentUserOptional,
    token: str = TokenHeader,
) -> AccessLinkCurrent:
    """What a link gives and what it's for, for whoever has it, and why the
    viewer can't use it, if they can't."""
    return to_link_current(
        session, get_link_by_token(session, token), current_user
    )


@router.post("/access-links/current/uses")
def post_current_access_link_use(
    session: SessionDep,
    current_user: CurrentUser,
    token: str = TokenHeader,
) -> AccessLinkCurrent:
    """Use a link signed in, granting its role on the whole project, or the
    parts it gives access to, to the user, so they keep it without the
    link, and reading a private project, adding to any access they have,
    never lowering it.

    Using one again changes nothing, so opening it again doesn't use it up.
    """
    link = get_link_by_token(session, token)
    problem = get_link_problem(link, current_user)
    if problem is not None:
        raise HTTPException(409, problem)
    # Made before the project was nested, so it's not what it was for
    if link.role_id is not None and link.project.superproject_id is not None:
        raise HTTPException(409, "Link no longer valid")
    # Before locking, since working out access from GitHub commits
    project = get_project_with_access(session, link.project, current_user)
    root = project.root
    # Locked, so concurrent uses can't both take its last
    link = get_link_by_token(session, token, lock=True)
    session.refresh(link)
    problem = get_link_problem(link, current_user)
    if problem is not None:
        raise HTTPException(409, problem)
    granted = False
    # Never more than write, whatever an old invite link was made with:
    # admins are added by name
    role_id = link.role_id
    if role_id is not None:
        role_id = min(role_id, ROLE_IDS["write"])
    if role_id is None and not link.project.is_public:
        role_id = ROLE_IDS["read"]
    if role_id is not None and root.owner_account.user_id != current_user.id:
        access = session.get(UserProjectAccess, (current_user.id, root.id))
        if access is None:
            session.add(
                UserProjectAccess(
                    user_id=current_user.id,
                    project_id=root.id,
                    role_id=role_id,
                    invited_by_user_id=link.created_by_user_id,
                    link_id=link.id,
                )
            )
            granted = True
        # A role outranks access from GitHub, so one below it would lower it,
        # and if an admin lowered or removed what this link gave, it stays so
        elif access.link_id != link.id and (
            max(
                -1 if access.role_id is None else access.role_id,
                ROLE_IDS.get(access.github_access or "", -1),
            )
            < role_id
        ):
            access.role_id = role_id
            access.link_id = link.id
            if access.invited_by_user_id is None:
                access.invited_by_user_id = link.created_by_user_id
            session.add(access)
            granted = True
    if not project.current_user_can_write:
        have = session.exec(
            select(ProjectPartAccess).where(
                ProjectPartAccess.user_id == current_user.id,
                ProjectPartAccess.project_id == link.project_id,
            )
        ).all()
        for g in link.part_access:
            if any(
                h.target_kind == g.target_kind
                and h.target_path == g.target_path
                and h.action == g.action
                and h.in_fork == g.in_fork
                and h.todo_id == g.todo_id
                for h in have
            ):
                continue
            session.add(
                ProjectPartAccess(
                    project_id=g.project_id,
                    target_kind=g.target_kind,
                    target_path=g.target_path,
                    action=g.action,
                    trusted=g.trusted,
                    in_fork=g.in_fork,
                    user_id=current_user.id,
                    via_link_id=link.id,
                    todo_id=g.todo_id,
                    granted_by_user_id=g.granted_by_user_id,
                    expires=g.expires,
                )
            )
            granted = True
    if granted:
        if link.max_uses is not None and count_uses(session, link) >= (
            link.max_uses
        ):
            session.rollback()
            raise HTTPException(409, "Link used up")
        link.use_count += 1
        mixpanel.user_used_access_link(
            current_user,
            link.project,
            role=link.role_id is not None,
            identity=link.identity,
        )
    # Someone a to-do was sent to by email has it once they sign in with it
    if link.todo_id is not None:
        todo = session.get(Todo, link.todo_id)
        if (
            todo is not None
            and todo.assignee_user_id is None
            and todo.assignee_email
            and current_user.email_verified
            and current_user.email.lower() == todo.assignee_email.lower()
        ):
            todo.assignee_user_id = current_user.id
            session.add(todo)
    link.updated = utcnow()
    session.add(link)
    session.commit()
    session.refresh(link)
    if granted and role_id is not None:
        app.projects.share_project_google_files(
            session=session, project=root, user_ids=[current_user.id]
        )
    return to_link_current(session, link, current_user)


def count_uses(session: Session, link: ProjectAccessLink) -> int:
    """How many have used a link: signed in, or, not signed in, by starting
    something answering it, e.g., a first comment."""
    n_guests = session.exec(
        select(func.count(func.distinct(Todo.secret_hash))).where(
            Todo.link_id == link.id, col(Todo.secret_hash).is_not(None)
        )
    ).one()
    return link.use_count + n_guests


def has_used(session: Session, link: ProjectAccessLink, user: User) -> bool:
    """Whether a user kept what a link gives by using it signed in."""
    return (
        session.exec(
            select(ProjectPartAccess.id).where(
                ProjectPartAccess.via_link_id == link.id,
                ProjectPartAccess.user_id == user.id,
            )
        ).first()
        is not None
        or session.exec(
            select(UserProjectAccess.user_id).where(
                UserProjectAccess.link_id == link.id,
                UserProjectAccess.user_id == user.id,
            )
        ).first()
        is not None
    )


def used_up(
    session: Session, link: ProjectAccessLink | None, secret: str | None
) -> bool:
    """Whether a link has no uses left for someone not signed in, who's
    known by the secret their browser keeps, if they've used it already."""
    if link is None or link.max_uses is None:
        return False
    known = secret is not None and (
        session.exec(
            select(Todo.id).where(
                Todo.link_id == link.id,
                Todo.secret_hash == hash_refresh_token(secret),
            )
        ).first()
        is not None
    )
    return not known and count_uses(session, link) >= link.max_uses
