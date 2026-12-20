"""Requests to work on part of a project, e.g., to comment on a document,
suggest changes to it, or edit it.

A writer sends one to someone, by email or to a Calkit user, or makes a
link anyone can use, and says who can answer it: anyone with the link, who
may give a name and email for their commits; someone signed in to Calkit;
or someone signed in with GitHub, whose suggestions go in a fork of theirs.
Accepting one grants what it asks, e.g., reading a private project to
comment on it, which only adds to the access someone has, and puts it on
their list of requests. It's answered in any number of change sets linked
to it, and completed, e.g., when one's submitted.

Someone suggesting changes unasked makes an inbound one, for the project's
writers to see.
"""

import logging
import posixpath
import uuid
from datetime import datetime, timedelta
from typing import Literal

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import ColumnElement
from sqlmodel import Session, col, func, or_, select

import app.projects
from app import messaging
from app.api.deps import CurrentUser, CurrentUserOptional, SessionDep
from app.config import settings
from app.core import utcnow
from app.models import CollabRequest, Project, User, UserProjectAccess
from app.models.core import ROLE_IDS
from app.security import generate_refresh_token, hash_refresh_token

logger = logging.getLogger(__name__)

router = APIRouter()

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
    "comment": "comment on",
    "suggest": "suggest changes to",
    "edit": "edit",
}


class CollabRequestPost(BaseModel):
    action: Literal["comment", "suggest", "edit"] = "suggest"
    target_kind: TargetKind = "project"
    target_path: str | None = Field(default=None, max_length=1024)
    target_key: str | None = Field(default=None, max_length=255)
    recipient_email: EmailStr | None = None
    recipient_name: str | None = Field(default=None, max_length=255)
    identity: Literal["anyone", "account", "github"] = "account"
    title: str | None = Field(default=None, max_length=255)
    message: str | None = Field(default=None, max_length=10_000)
    due: datetime | None = None
    expires_days: int | None = Field(default=None, ge=1, le=365)


class CollabRequestPublic(BaseModel):
    id: uuid.UUID
    direction: Literal["outbound", "inbound"]
    action: Literal["comment", "suggest", "edit"]
    target_kind: str
    target_path: str | None = None
    target_key: str | None = None
    recipient_email: str | None = None
    recipient_name: str | None = None
    # The Calkit account it's for, if it's for one
    recipient_account_name: str | None = None
    identity: Literal["anyone", "account", "github"]
    title: str | None = None
    message: str | None = None
    due: datetime | None = None
    expires: datetime | None = None
    status: Literal[
        "pending", "accepted", "completed", "cancelled", "declined"
    ]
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


class CollabRequestCreated(CollabRequestPublic):
    # Shown once; only its hash is kept
    token: str
    url: str
    emailed: bool = False


class CollabRequestPatch(BaseModel):
    status: Literal[
        "pending", "accepted", "completed", "cancelled", "declined"
    ]


class CollabRequestLink(CollabRequestPublic):
    is_public: bool
    # Why the viewer can't answer it, if they can't
    problem: str | None = None


def has_expired(request: CollabRequest) -> bool:
    return request.expires is not None and request.expires < utcnow()


def check_request(
    session: Session,
    request: CollabRequest,
    user: User | None,
    path: str | None = None,
) -> None:
    """Raise a 409 saying why the user can't answer a request, e.g., to
    save a file at a path in the project, if they can't.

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
    if request.identity != "anyone" and user is None:
        raise HTTPException(409, "Sign in to answer")
    if request.identity == "github" and not (user and user.github_username):
        raise HTTPException(409, "Sign in with GitHub to answer")
    if user is not None and (
        (request.recipient_user_id and user.id != request.recipient_user_id)
        or (
            request.recipient_email
            and request.recipient_user_id is None
            and not (
                user.email_verified
                and user.email.lower() == request.recipient_email.lower()
            )
        )
    ):
        raise HTTPException(409, "Request is for someone else")
    if user is None and (request.recipient_user_id or request.recipient_email):
        raise HTTPException(409, "Sign in to answer")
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


def get_request_by_token(session: Session, token: str) -> CollabRequest:
    request = session.exec(
        select(CollabRequest).where(
            CollabRequest.token_hash == hash_refresh_token(token)
        )
    ).first()
    if request is None:
        raise HTTPException(404, "Request not found")
    return request


def _to_public(
    session: Session, request: CollabRequest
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
        title=request.title,
        message=request.message,
        due=request.due,
        expires=request.expires,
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
    )


def can_write(project: Project) -> bool:
    return project.current_user_access in ("write", "admin", "owner")


@router.post("/projects/{owner_name}/{project_name}/collab-requests")
def post_project_collab_request(
    owner_name: str,
    project_name: str,
    req: CollabRequestPost,
    session: SessionDep,
    current_user: CurrentUser,
) -> CollabRequestCreated:
    """Ask someone, or anyone with the link, to work on part of a project,
    emailing them the link if an email is given.
    """
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="write",
    )
    if not project.is_public and req.identity == "anyone":
        raise HTTPException(400, "Private projects need sign-in to answer")
    if req.target_kind != "project" and not req.target_path:
        raise HTTPException(400, f"Path needed for {req.target_kind}")
    recipient = None
    if req.recipient_email:
        recipient = session.exec(
            select(User).where(
                func.lower(User.email) == str(req.recipient_email).lower()
            )
        ).first()
        # Only someone known to have the address is who it's for
        if recipient is not None and not recipient.email_verified:
            recipient = None
    token = generate_refresh_token()
    request = CollabRequest(
        project_id=project.id,
        created_by_user_id=current_user.id,
        token_hash=hash_refresh_token(token),
        action=req.action,
        target_kind=req.target_kind,
        target_path=req.target_path,
        target_key=req.target_key,
        recipient_user_id=recipient.id if recipient else None,
        recipient_email=str(req.recipient_email)
        if req.recipient_email
        else None,
        recipient_name=req.recipient_name,
        identity=req.identity,
        title=req.title,
        message=req.message,
        due=req.due,
        expires=utcnow() + timedelta(days=req.expires_days)
        if req.expires_days
        else None,
    )
    session.add(request)
    session.commit()
    session.refresh(request)
    url = f"{settings.frontend_host.rstrip('/')}/requests/{token}"
    # Best-effort, since the link can be sent another way
    emailed = False
    if req.recipient_email and settings.emails_enabled:
        target = req.target_path or project.title or project.address
        email_data = messaging.generate_collab_request_email(
            project_name=project.address,
            requester=current_user.full_name or current_user.account.name,
            ask=ASKS[req.action],
            target=target,
            message=req.message,
            due=req.due,
            link=url,
        )
        try:
            messaging.send_email(
                email_to=str(req.recipient_email),
                subject=email_data.subject,
                html_content=email_data.html_content,
            )
            emailed = True
        except Exception:
            logger.exception(
                f"Failed to send request email to {req.recipient_email}"
            )
    return CollabRequestCreated(
        **_to_public(session, request).model_dump(),
        token=token,
        url=url,
        emailed=emailed,
    )


@router.get("/projects/{owner_name}/{project_name}/collab-requests")
def get_project_collab_requests(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUser,
    status: Literal["active", "done"] = "active",
) -> list[CollabRequestPublic]:
    """A project's requests, for its writers, or else those for or by the
    user, still to do, i.e., pending or accepted, or done, latest first.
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
        query = query.where(_get_for_user_filter(current_user))
    active = col(CollabRequest.status).in_(("pending", "accepted"))
    query = query.where(active if status == "active" else ~active)
    requests = session.exec(
        query.order_by(col(CollabRequest.created).desc()).limit(200)
    ).all()
    return [_to_public(session, r) for r in requests]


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


@router.get("/user/collab-requests")
def get_user_collab_requests(
    session: SessionDep, current_user: CurrentUser
) -> list[CollabRequestPublic]:
    """Requests for the user to do, across projects, soonest due first."""
    requests = session.exec(
        select(CollabRequest)
        .where(CollabRequest.direction == "outbound")
        .where(col(CollabRequest.status).in_(("pending", "accepted")))
        .where(_get_for_user_filter(current_user, by_them=False))
        .order_by(
            col(CollabRequest.due).asc().nulls_last(),
            col(CollabRequest.created).desc(),
        )
        .limit(200)
    ).all()
    return [_to_public(session, r) for r in requests if not has_expired(r)]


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
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=current_user,
        min_access_level="read",
    )
    request = session.get(CollabRequest, request_id)
    if request is None or request.project_id != project.id:
        raise HTTPException(404, "Request not found")
    if not can_write(project):
        if req.status not in ("accepted", "declined", "completed"):
            raise HTTPException(403, "Only writers can change that")
        check_request(session, request, current_user)
    if req.status == "accepted":
        _accept(session, project, request, current_user)
    if req.status == "completed" and request.status != "completed":
        request.completed = utcnow()
        request.completed_by_user_id = current_user.id
    request.status = req.status
    request.updated = utcnow()
    session.add(request)
    session.commit()
    session.refresh(request)
    return _to_public(session, request)


def _accept(
    session: Session, project: Project, request: CollabRequest, user: User
) -> None:
    """Grant what a request asks of whoever it's for, e.g., reading a
    private project, adding to any access they have, never lowering it.
    """
    # Only one that's for someone is theirs; a link for anyone stays pending
    if request.recipient_user_id or request.recipient_email:
        request.accepted = request.accepted or utcnow()
        request.accepted_by_user_id = user.id
        request.status = "accepted"
    if project.is_public or can_write(project):
        return
    root = project.root
    access = session.get(UserProjectAccess, (user.id, root.id))
    if access is None:
        session.add(
            UserProjectAccess(
                user_id=user.id,
                project_id=root.id,
                role_id=ROLE_IDS["read"],
                invited_by_user_id=request.created_by_user_id,
            )
        )
    elif access.role_id is None:
        access.role_id = ROLE_IDS["read"]
        session.add(access)


@router.get("/collab-requests/{token}")
def get_collab_request_link(
    token: str, session: SessionDep, current_user: CurrentUserOptional
) -> CollabRequestLink:
    """What a request's link asks, for anyone with it, and why the viewer
    can't answer it, if they can't.
    """
    request = get_request_by_token(session, token)
    problem = None
    try:
        check_request(session, request, current_user)
    except HTTPException as e:
        problem = str(e.detail)
    return CollabRequestLink(
        **_to_public(session, request).model_dump(),
        is_public=request.project.is_public,
        problem=problem,
    )


@router.post("/collab-requests/{token}/acceptance")
def post_collab_request_acceptance(
    token: str, session: SessionDep, current_user: CurrentUser
) -> CollabRequestLink:
    """Accept a request by its link, granting what it asks."""
    request = get_request_by_token(session, token)
    check_request(session, request, current_user)
    project = request.project
    # Whether they can write already, which a request never lowers
    project = app.projects.get_project(
        session=session,
        owner_name=project.owner_account.name,
        project_name=project.address,
        current_user=current_user,
    )
    _accept(session, project, request, current_user)
    request.updated = utcnow()
    session.add(request)
    session.commit()
    session.refresh(request)
    return CollabRequestLink(
        **_to_public(session, request).model_dump(),
        is_public=request.project.is_public,
    )
