"""Requests to work on part of a project, e.g., to view a project, comment
on a document, suggest changes to it, or edit it.

A writer sends one to a Calkit user, who's notified, or to an email, or
makes a link, and says who can answer it: anyone with the link, who may
give a name and email for their commits; someone signed in to Calkit;
someone signed in with the recipient's verified email; or someone signed in
with GitHub, whose suggestions go in a fork of theirs. Accepting one grants
what it asks, e.g., reading a private project to comment on it, or writing
to a project asked to edit it, which is how collaborators are invited, and
only ever adds to someone's access. It's answered in any number of change
sets linked to it, and completed, e.g., when one's submitted.

One with neither a link nor a recipient is open to anyone who can read the
project, e.g., letting the public suggest changes, which is off without
one. Someone suggesting changes unasked makes an inbound one, for the
project's writers to see.
"""

import logging
import posixpath
import uuid
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, Header, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import ColumnElement
from sqlmodel import Session, and_, col, func, or_, select

import app.projects
from app import messaging
from app.api.deps import CurrentUser, CurrentUserOptional, SessionDep
from app.config import settings
from app.core import utcnow
from app.models import (
    Account,
    ChangeSet,
    CollabRequest,
    Notification,
    PendingComment,
    Project,
    User,
    UserProjectAccess,
)
from app.models.core import ROLE_IDS
from app.security import (
    decrypt_secret,
    encrypt_secret,
    generate_refresh_token,
    hash_refresh_token,
)

logger = logging.getLogger(__name__)

router = APIRouter()

Action = Literal["view", "comment", "suggest", "edit"]
Identity = Literal["anyone", "account", "verified", "github"]
Status = Literal["pending", "accepted", "completed", "cancelled", "declined"]
TargetKind = Literal[
    "project",
    "document",
    "path",
    "section",
    "figure",
    "table",
    "publication",
    "presentation",
    "release",
    "stage",
    "notebook",
    "script",
    "reference",
    "dataset",
]

# What each action asks, for emails, e.g., "suggest changes to paper.qmd"
ASKS = {
    "view": "view",
    "comment": "comment on",
    "suggest": "suggest changes to",
    "edit": "edit",
}
# What someone not signed in can be asked to do: nothing that changes what
# the project's CI runs, since comments are checked to change nothing else
ANYONE_ASKS = ("view", "comment")


class CollabRequestPost(BaseModel):
    action: Action = "suggest"
    target_kind: TargetKind = "project"
    target_path: str | None = Field(default=None, max_length=1024)
    target_key: str | None = Field(default=None, max_length=255)
    # Who it's for: a Calkit account, by name, or an email, if anyone
    recipient_account_name: str | None = Field(default=None, max_length=64)
    recipient_email: EmailStr | None = None
    recipient_name: str | None = Field(default=None, max_length=255)
    identity: Identity = "account"
    # Whether to make a link; one for someone without an account always has
    # one, and one with neither a link nor a recipient is open to anyone who
    # can read the project
    link: bool = True
    title: str | None = Field(default=None, max_length=255)
    message: str | None = Field(default=None, max_length=10_000)
    due: datetime | None = None
    expires_days: int | None = Field(default=None, ge=1, le=365)
    max_uses: int | None = Field(default=None, ge=1)


class CollabRequestPublic(BaseModel):
    id: uuid.UUID
    direction: Literal["outbound", "inbound"]
    action: Action
    target_kind: str
    target_path: str | None = None
    target_key: str | None = None
    recipient_email: str | None = None
    recipient_name: str | None = None
    # The Calkit account it's for, if it's for one
    recipient_account_name: str | None = None
    identity: Identity
    has_link: bool
    # Open to anyone who can read the project, having neither a link nor a
    # recipient
    is_open: bool
    title: str | None = None
    message: str | None = None
    due: datetime | None = None
    expires: datetime | None = None
    max_uses: int | None = None
    use_count: int = 0
    status: Status
    accepted: datetime | None = None
    completed: datetime | None = None
    # Who completed it, by account name, or else email
    completed_by: str | None = None
    # Who asked, by account name
    created_by: str | None = None
    created: datetime
    updated: datetime
    # The project it's in, for listing someone's requests across projects
    owner_name: str
    project_name: str
    n_change_sets: int = 0
    # What answering it left waiting on a writer: submitted change sets, and
    # comments not yet accepted or rejected
    n_to_review: int = 0
    n_pending_comments: int = 0
    # Its link, for whoever sent it or can manage it
    url: str | None = None


class CollabRequestCreated(CollabRequestPublic):
    token: str | None = None
    emailed: bool = False
    notified: bool = False


class CollabRequestPatch(BaseModel):
    status: Status


class CollabRequestLink(CollabRequestPublic):
    is_public: bool
    # Why the viewer can't answer it, if they can't
    problem: str | None = None
    # Whether the viewer can answer it now, but must sign in to submit
    sign_in_at_submit: bool = False


def has_expired(request: CollabRequest) -> bool:
    return request.expires is not None and request.expires < utcnow()


def has_recipient(request: CollabRequest) -> bool:
    return bool(request.recipient_user_id or request.recipient_email)


def is_open(request: CollabRequest) -> bool:
    return (
        request.direction == "outbound"
        and request.token_hash is None
        and not has_recipient(request)
    )


def get_granted_role(
    project: Project, action: str, target_kind: str
) -> str | None:
    """The role accepting a request grants on its project, or the
    top-level project it's in: writing, to edit the whole project, or else
    reading, if it's private.
    """
    if action == "edit" and target_kind == "project":
        return "write"
    if not project.is_public:
        return "read"
    return None


def can_sign_in_at_submit(request: CollabRequest) -> bool:
    """Whether someone with a request's link can comment or suggest before
    signing in, which they do to submit, e.g., so a reviewer sees what
    they're asked before making an account.

    Nothing they save runs in CI until a pull request is opened, and on a
    private project, signing in is how they read it.
    """
    return (
        request.project.is_public
        and request.token_hash is not None
        and request.identity in ("account", "verified")
        and request.action in ("comment", "suggest")
    )


def check_request(
    session: Session,
    request: CollabRequest,
    user: User | None,
    path: str | None = None,
    sign_in_later: bool = False,
) -> None:
    """Raise a 409 saying why the user can't answer a request, e.g., to
    save a file at a path in the project, if they can't, or, with
    ``sign_in_later``, only once they submit, for one that allows it.

    Checked on every use, so cancelling or expiring one stops it.
    """
    if request.direction != "outbound":
        raise HTTPException(409, "Not a request to answer")
    if request.status in ("cancelled", "declined"):
        raise HTTPException(409, f"Request {request.status}")
    if has_expired(request):
        raise HTTPException(409, "Request expired")
    if (
        request.accepted_by_user_id is not None
        and (user is None or user.id != request.accepted_by_user_id)
        and request.status != "pending"
    ):
        raise HTTPException(409, "Request accepted by someone else")
    if is_open(request) and request.identity != "github":
        raise HTTPException(409, "Open requests need GitHub sign-in")
    if request.identity == "anyone" and request.action not in ANYONE_ASKS:
        raise HTTPException(409, "Sign in to answer")
    if (
        request.identity != "anyone"
        and user is None
        and not (sign_in_later and can_sign_in_at_submit(request))
    ):
        raise HTTPException(409, "Sign in to answer")
    if request.identity == "github" and not (user and user.github_username):
        raise HTTPException(409, "Sign in with GitHub to answer")
    if user is not None and (
        (request.recipient_user_id and user.id != request.recipient_user_id)
        or (
            request.identity == "verified"
            and request.recipient_user_id is None
            and not (
                user.email_verified
                and user.email.lower()
                == (request.recipient_email or "").lower()
            )
        )
    ):
        raise HTTPException(409, "Request is for someone else")
    if path is not None and request.action == "view":
        raise HTTPException(409, "Request is to view")
    # A document's request covers the files in its folder, e.g., what it
    # includes, and a folder's, what's in it
    if path is not None and request.target_kind != "project":
        target = posixpath.normpath(request.target_path or ".")
        root = (
            target
            if request.target_kind == "path"
            else (posixpath.dirname(target))
        )
        if root not in ("", ".") and not (
            path == target or path.startswith(f"{root}/")
        ):
            raise HTTPException(409, f"Request doesn't cover {path}")


def get_request_by_token(
    session: Session, token: str, lock: bool = False
) -> CollabRequest:
    query = select(CollabRequest).where(
        CollabRequest.token_hash == hash_refresh_token(token)
    )
    request = session.exec(query.with_for_update() if lock else query).first()
    if request is None:
        raise HTTPException(404, "Request not found")
    return request


def complete_request(
    session: Session,
    request: CollabRequest | None,
    user_id: uuid.UUID | None,
    email: str | None,
    accepted: bool = False,
) -> None:
    """Mark a request completed once answered: one for someone when they
    answer it, and one for anyone with its link once an answer is accepted,
    e.g., its pull request merged, though its link still works.

    One open to anyone who can read the project stays open.
    """
    if (
        request is None
        or request.direction != "outbound"
        or request.status not in ("pending", "accepted")
        or is_open(request)
        or not (accepted or has_recipient(request))
    ):
        return
    now = utcnow()
    request.status = "completed"
    request.completed = now
    request.completed_by_user_id = user_id
    request.completed_by_email = None if user_id else email
    request.updated = now
    session.add(request)


def get_n_uses(session: Session, request: CollabRequest) -> int:
    """How many times a request has been used: by accepting one that grants
    access, or starting a change set answering it, which someone doing both
    counts once, though two people doing one each count once too.
    """
    n_change_sets = session.exec(
        select(func.count())
        .select_from(ChangeSet)
        .where(ChangeSet.request_id == request.id)
    ).one()
    return max(request.use_count, n_change_sets)


def get_link_url(
    request: CollabRequest, user: User | None, access: str | None
) -> str | None:
    """A request's link while it can be used, for whoever sent it, or its
    project's admins, or writers for one granting nothing they can't do.
    """
    if (
        request.token_encrypted is None
        or user is None
        or request.status not in ("pending", "accepted")
        or has_expired(request)
    ):
        return None
    admin = access in ("admin", "owner")
    grants = request.action == "edit" or (
        get_granted_role(request.project, request.action, request.target_kind)
        is not None
    )
    if not (
        request.created_by_user_id == user.id
        or admin
        or (access == "write" and not grants)
    ):
        return None
    try:
        token = decrypt_secret(request.token_encrypted)
    except ValueError:
        return None
    return f"{settings.frontend_host.rstrip('/')}/requests#{token}"


def _to_public(
    session: Session, request: CollabRequest, url: str | None = None
) -> CollabRequestPublic:
    def get_account_name(user_id: uuid.UUID | None) -> str | None:
        user = session.get(User, user_id) if user_id else None
        return user.account.name if user else None

    project = request.project
    return CollabRequestPublic(
        id=request.id,
        direction=request.direction,
        action=request.action,
        target_kind=request.target_kind,
        target_path=request.target_path,
        target_key=request.target_key,
        recipient_email=request.recipient_email,
        recipient_name=request.recipient_name,
        recipient_account_name=get_account_name(request.recipient_user_id),
        identity=request.identity,
        has_link=request.token_hash is not None,
        is_open=is_open(request),
        title=request.title,
        message=request.message,
        due=request.due,
        expires=request.expires,
        max_uses=request.max_uses,
        use_count=request.use_count,
        status=request.status,
        accepted=request.accepted,
        completed=request.completed,
        completed_by=get_account_name(request.completed_by_user_id)
        or request.completed_by_email,
        created_by=get_account_name(request.created_by_user_id),
        created=request.created,
        updated=request.updated,
        owner_name=project.owner_account.name,
        project_name=project.address,
        n_change_sets=len(request.change_sets),
        n_to_review=sum(
            1
            for c in request.change_sets
            if c.status == "submitted" and c.archived is None
        ),
        n_pending_comments=session.exec(
            select(func.count())
            .select_from(PendingComment)
            .where(PendingComment.request_id == request.id)
        ).one(),
        url=url,
    )


def can_write(project: Project) -> bool:
    return project.current_user_access in ("write", "admin", "owner")


def is_for_user(request: CollabRequest, user: User) -> bool:
    """Whether a request is on a user's list: sent to their account or an
    address they're known to have, or accepted by them.
    """
    return (
        user.id in (request.recipient_user_id, request.accepted_by_user_id)
        or user.email_verified
        and user.email.lower() == (request.recipient_email or "").lower()
    )


def _get_project_with_access(
    session: Session, project: Project, user: User
) -> Project:
    """A request's project with the user's access, which is none for someone
    invited to a private one they can't read yet.
    """
    try:
        return app.projects.get_project(
            session=session,
            owner_name=project.owner_account.name,
            project_name=project.address,
            current_user=user,
        )
    except HTTPException as e:
        if e.status_code != 403:
            raise
        project.current_user_access = None
        return project


@router.post("/projects/{owner_name}/{project_name}/collab-requests")
def post_project_collab_request(
    owner_name: str,
    project_name: str,
    req: CollabRequestPost,
    session: SessionDep,
    current_user: CurrentUser,
) -> CollabRequestCreated:
    """Ask someone, or anyone with the link or who can read the project, to
    work on part of it, emailing and notifying whoever it's for.

    Only admins ask for what grants access, e.g., to view a private project
    or edit a whole one, as an invitation to collaborate.
    """
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    # Edits too, even of a document, since they can go straight to the
    # default branch
    role = get_granted_role(project, req.action, req.target_kind)
    if (
        role is not None or req.action == "edit"
    ) and project.current_user_access not in ("admin", "owner"):
        raise HTTPException(403, "Only admins can grant access")
    if not project.is_public and req.identity == "anyone":
        raise HTTPException(400, "Private projects need sign-in to answer")
    if req.identity == "anyone" and req.action not in ANYONE_ASKS:
        raise HTTPException(400, f"Asking to {req.action} needs sign-in")
    # As the project's files are named, e.g., from "/paper/paper.qmd"
    target_path = (
        posixpath.normpath(req.target_path.strip()).strip("/")
        if req.target_path
        else None
    )
    if target_path in ("", "."):
        target_path = None
    if target_path is not None and target_path.split("/")[0] == "..":
        raise HTTPException(400, "Path outside project")
    if req.target_kind != "project" and not target_path:
        raise HTTPException(400, f"Path needed for {req.target_kind}")
    # Who it's for, if a Calkit user, by account name, or an email they're
    # known to have
    recipient = None
    if req.recipient_account_name:
        account = session.exec(
            select(Account).where(Account.name == req.recipient_account_name)
        ).first()
        if account is None or account.user is None:
            raise HTTPException(404, f"No user {req.recipient_account_name}")
        recipient = account.user
    elif req.recipient_email:
        recipient = session.exec(
            select(User).where(
                func.lower(User.email) == str(req.recipient_email).lower()
            )
        ).first()
        if recipient is not None and not recipient.email_verified:
            recipient = None
    recipient_email = (
        str(req.recipient_email)
        if req.recipient_email
        else (recipient.email if recipient else None)
    )
    if req.identity == "verified" and not recipient_email:
        raise HTTPException(400, "Email needed to verify")
    # Someone without an account finds it by its link
    has_link = req.link or (recipient is None and bool(recipient_email))
    # One open to anyone who can read the project is answered in their own
    # fork, so the project's CI treats it as any outsider's pull request,
    # without its secrets or a token that can write to it
    if not has_link and not recipient_email:
        if req.action not in ("comment", "suggest"):
            raise HTTPException(400, "Open requests are to comment or suggest")
        if req.identity != "github":
            raise HTTPException(400, "Open requests need GitHub sign-in")
    token = generate_refresh_token() if has_link else None
    request = CollabRequest(
        project_id=project.id,
        created_by_user_id=current_user.id,
        token_hash=hash_refresh_token(token) if token else None,
        token_encrypted=encrypt_secret(token) if token else None,
        action=req.action,
        target_kind=req.target_kind,
        target_path=target_path,
        target_key=req.target_key,
        recipient_user_id=recipient.id if recipient else None,
        recipient_email=recipient_email,
        recipient_name=req.recipient_name,
        identity=req.identity,
        title=req.title,
        message=req.message,
        due=req.due,
        expires=utcnow() + timedelta(days=req.expires_days)
        if req.expires_days
        else None,
        max_uses=req.max_uses,
    )
    session.add(request)
    frontend = settings.frontend_host.rstrip("/")
    url = f"{frontend}/requests#{token}" if token else None
    requester = current_user.full_name or current_user.account.name
    target = req.target_path or project.address
    # Notified on the hub, linking to their requests, not the link, which
    # only its hash is kept of
    if recipient is not None:
        session.add(
            Notification(
                user_id=recipient.id,
                project_id=project.id,
                message=(
                    f"{requester} asked you to {ASKS[req.action]} {target}"
                )[:500],
                link="/collaboration",
            )
        )
    session.commit()
    session.refresh(request)
    # Best-effort, since the link can be sent another way
    emailed = False
    if recipient_email and settings.emails_enabled:
        email_data = messaging.generate_collab_request_email(
            project_name=project.address,
            requester=requester,
            ask=ASKS[req.action],
            target=target,
            message=req.message,
            due=req.due,
            link=url or f"{frontend}/collaboration",
        )
        try:
            messaging.send_email(
                email_to=recipient_email,
                subject=email_data.subject,
                html_content=email_data.html_content,
            )
            emailed = True
        except Exception:
            logger.exception(f"Failed to send request email to {recipient}")
    return CollabRequestCreated(
        **_to_public(session, request, url=url).model_dump(),
        token=token,
        emailed=emailed,
        notified=recipient is not None,
    )


def _get_for_user_filter(
    user: User, by_them: bool = True
) -> ColumnElement[bool]:
    """Which requests are for a user, or, if ``by_them``, by them."""
    clauses: list[ColumnElement[bool]] = [
        col(CollabRequest.recipient_user_id) == user.id,
        col(CollabRequest.accepted_by_user_id) == user.id,
    ]
    if by_them:
        clauses.append(col(CollabRequest.created_by_user_id) == user.id)
    # By an address they're known to have
    if user.email_verified:
        clauses.append(
            func.lower(col(CollabRequest.recipient_email))
            == user.email.lower()
        )
    return or_(*clauses)


@router.get("/projects/{owner_name}/{project_name}/collab-requests")
def get_project_collab_requests(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
    status: Literal["active", "done"] = "active",
) -> list[CollabRequestPublic]:
    """A project's requests, for its writers, or else those open to anyone
    who can read it and those for or by the user, still to do, i.e.,
    pending or accepted, or done, latest first.
    """
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    query = select(CollabRequest).where(CollabRequest.project_id == project.id)
    if not can_write(project):
        open_filter = and_(
            col(CollabRequest.direction) == "outbound",
            col(CollabRequest.token_hash).is_(None),
            col(CollabRequest.recipient_user_id).is_(None),
            col(CollabRequest.recipient_email).is_(None),
        )
        query = query.where(
            or_(open_filter, _get_for_user_filter(current_user))
            if current_user
            else open_filter
        )
    active = col(CollabRequest.status).in_(("pending", "accepted"))
    query = query.where(active if status == "active" else ~active)
    requests = session.exec(
        query.order_by(col(CollabRequest.created).desc()).limit(200)
    ).all()
    return [
        _to_public(
            session,
            r,
            url=get_link_url(r, current_user, project.current_user_access),
        )
        for r in requests
        if status == "done" or not has_expired(r)
    ]


@router.get("/user/collab-requests")
def get_user_collab_requests(
    session: SessionDep,
    current_user: CurrentUser,
    sent: bool = False,
    status: Literal["active", "done"] = "active",
) -> list[CollabRequestPublic]:
    """Requests for the user to do, across projects, soonest due first, or,
    if ``sent``, those they sent, latest first.
    """
    query = select(CollabRequest).where(CollabRequest.direction == "outbound")
    active = col(CollabRequest.status).in_(("pending", "accepted"))
    query = query.where(active if status == "active" else ~active)
    if sent:
        query = query.where(
            col(CollabRequest.created_by_user_id) == current_user.id
        ).order_by(col(CollabRequest.created).desc())
    else:
        query = query.where(
            _get_for_user_filter(current_user, by_them=False)
        ).order_by(
            col(CollabRequest.due).asc().nulls_last(),
            col(CollabRequest.created).desc(),
        )
    requests = session.exec(query.limit(200)).all()
    return [
        _to_public(
            session,
            r,
            url=get_link_url(r, current_user, None) if sent else None,
        )
        for r in requests
        if status == "done" or not has_expired(r)
    ]


@router.patch(
    "/projects/{owner_name}/{project_name}/collab-requests/{request_id}"
)
def patch_project_collab_request(
    owner_name: str,
    project_name: str,
    request_id: uuid.UUID,
    req: CollabRequestPatch,
    session: SessionDep,
    current_user: CurrentUser,
) -> CollabRequestPublic:
    """Change a request's status: its writers cancel, reopen, or decline
    one, or mark one completed, and whoever it's for accepts, declines, or
    marks it completed.
    """
    # Locked, so concurrent acceptances can't both take its last use
    request = session.get(CollabRequest, request_id, with_for_update=True)
    if (
        request is None
        or request.project.owner_account.name != owner_name
        or request.project.address != project_name
    ):
        raise HTTPException(404, "Request not found")
    project = _get_project_with_access(session, request.project, current_user)
    for_user = is_for_user(request, current_user)
    # Its writers manage it, and only admins one granting access or to
    # edit, as only they make them
    grants = request.action == "edit" or (
        get_granted_role(project, request.action, request.target_kind)
        is not None
    )
    manages = can_write(project) and (
        project.current_user_access in ("admin", "owner") or not grants
    )
    # Only whoever it's for accepts it, and acts on it as checked for them,
    # unless they also manage it
    if req.status == "accepted" or (for_user and not manages):
        if not for_user:
            raise HTTPException(
                403 if can_write(project) else 404,
                "Only whoever it's for accepts it"
                if can_write(project)
                else "Request not found",
            )
        if req.status not in ("accepted", "declined", "completed"):
            raise HTTPException(403, "Only writers can change that")
        check_request(session, request, current_user)
    elif not manages:
        if not can_write(project):
            raise HTTPException(404, "Request not found")
        raise HTTPException(403, "Only admins can change that")
    # For good, so cancelling one can't be undone by anyone
    if request.status == "cancelled" and req.status != "cancelled":
        raise HTTPException(409, "Request cancelled")
    granted = False
    if req.status == "accepted":
        granted = _accept(session, project, request, current_user)
        if granted:
            if request.max_uses is not None and (
                get_n_uses(session, request) >= request.max_uses
            ):
                session.rollback()
                raise HTTPException(409, "Request used up")
            request.use_count += 1
    if req.status == "completed" and request.status != "completed":
        request.completed = utcnow()
        request.completed_by_user_id = current_user.id
    request.status = req.status
    request.updated = utcnow()
    session.add(request)
    session.commit()
    session.refresh(request)
    if granted:
        app.projects.share_project_google_files(
            session=session, project=project.root, user_ids=[current_user.id]
        )
    return _to_public(session, request)


def _accept(
    session: Session, project: Project, request: CollabRequest, user: User
) -> bool:
    """Grant what a request asks of whoever accepts it, e.g., reading a
    private project, adding to any access they have, never lowering it,
    and say whether they got access they didn't have.

    One for someone becomes theirs, in progress, and a link for anyone stays
    pending.
    """
    if has_recipient(request) and request.accepted_by_user_id != user.id:
        request.accepted = utcnow()
        request.accepted_by_user_id = user.id
        request.status = "accepted"
    role = get_granted_role(project, request.action, request.target_kind)
    root = project.root
    if role is None or root.owner_account.user_id == user.id:
        return False
    role_id = ROLE_IDS[role]
    access = session.get(UserProjectAccess, (user.id, root.id))
    if access is None:
        session.add(
            UserProjectAccess(
                user_id=user.id,
                project_id=root.id,
                role_id=role_id,
                invited_by_user_id=request.created_by_user_id,
                request_id=request.id,
            )
        )
        return True
    if access.role_id is not None and access.role_id >= role_id:
        return False
    access.role_id = role_id
    access.request_id = request.id
    if access.invited_by_user_id is None:
        access.invited_by_user_id = request.created_by_user_id
    session.add(access)
    return True


# A link's token, which its URL keeps after the "#", and requests send in
# a header, so it's in no server's logs
TokenHeader = Header(alias="X-Collab-Request-Token")


@router.get("/collab-requests/link")
def get_collab_request_link(
    session: SessionDep,
    current_user: CurrentUserOptional,
    token: str = TokenHeader,
) -> CollabRequestLink:
    """What a request's link asks, for anyone with it, and why the viewer
    can't answer it, if they can't.
    """
    request = get_request_by_token(session, token)
    problem = None
    try:
        check_request(session, request, current_user, sign_in_later=True)
    except HTTPException as e:
        problem = str(e.detail)
    return CollabRequestLink(
        **_to_public(session, request).model_dump(),
        is_public=request.project.is_public,
        problem=problem,
        sign_in_at_submit=(
            current_user is None and can_sign_in_at_submit(request)
        ),
    )


@router.post("/collab-requests/link/acceptance")
def post_collab_request_acceptance(
    session: SessionDep,
    current_user: CurrentUser,
    token: str = TokenHeader,
) -> CollabRequestLink:
    """Accept a request by its link, granting what it asks, e.g., joining a
    project as a collaborator.

    Accepting again changes nothing, so opening its link again doesn't use
    it up.
    """
    # Locked, so concurrent acceptances can't both take its last use
    request = get_request_by_token(session, token, lock=True)
    check_request(session, request, current_user)
    # Whether they can write already, which a request never lowers
    project = _get_project_with_access(session, request.project, current_user)
    granted = _accept(session, project, request, current_user)
    if granted:
        if request.max_uses is not None and (
            get_n_uses(session, request) >= request.max_uses
        ):
            session.rollback()
            raise HTTPException(409, "Request used up")
        request.use_count += 1
    request.updated = utcnow()
    session.add(request)
    session.commit()
    session.refresh(request)
    if granted:
        app.projects.share_project_google_files(
            session=session, project=project.root, user_ids=[current_user.id]
        )
    return CollabRequestLink(
        **_to_public(session, request).model_dump(),
        is_public=request.project.is_public,
    )
