"""Tests for ``app.api.routes.projects.collab_requests``."""

import uuid
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import users
from app.api.routes.projects.collab_requests import check_request
from app.core import utcnow
from app.models import (
    CollabRequest,
    Notification,
    Project,
    UserCreate,
    UserProjectAccess,
)
from app.models.core import ROLE_IDS
from app.tests import authentication_token_from_email, create_random_user


def with_token(
    token: str, headers: dict[str, str] | None = None
) -> dict[str, str]:
    return {"X-Collab-Request-Token": token} | (headers or {})


def test_project_collab_requests(client: TestClient, db: Session) -> None:
    suffix = uuid.uuid4().hex[:8]
    owner = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"owner-{suffix}@example.com",
            password="ownerpassword123",
            account_name=f"owner{suffix}",
        ),
    )
    projects = {}
    for name, is_public in ((f"pub{suffix}", True), (f"priv{suffix}", False)):
        projects[name] = Project(
            name=name,
            title=name,
            git_repo_url=f"https://github.com/o/{name}",
            owner_account_id=owner.account.id,
            is_public=is_public,
        )
        db.add(projects[name])
    # A PI with a verified email, a writer, and someone else
    pi = create_random_user(db)
    pi.email_verified_at = utcnow()
    writer = create_random_user(db)
    third = create_random_user(db)
    db.add(pi)
    db.commit()
    public, private = projects.values()
    db.add(
        UserProjectAccess(
            user_id=writer.id, project_id=private.id, role_id=ROLE_IDS["write"]
        )
    )
    db.commit()

    def get_project(
        session: Session,
        owner_name: str,
        project_name: str,
        current_user: Any = None,
        min_access_level: str | None = None,
        **kwargs: Any,
    ) -> Project:
        project = session.get(Project, projects[project_name].id)
        assert project is not None
        access = None
        if current_user is not None and current_user.id == owner.id:
            access = "owner"
        elif current_user is not None:
            row = session.get(UserProjectAccess, (current_user.id, project.id))
            if row is not None and row.role_id is not None:
                access = row.role_name
        if access is None and project.is_public:
            access = "read"
        levels = ["read", "write", "admin", "owner"]
        if min_access_level is not None and (
            access is None
            or levels.index(access) < levels.index(min_access_level)
        ):
            raise HTTPException(403)
        project.current_user_access = access  # type: ignore[assignment]
        return project

    headers = {
        user.id: authentication_token_from_email(
            client=client, email=user.email, db=db
        )
        for user in (owner, pi, writer, third)
    }
    pub = f"/projects/{owner.account.name}/{public.name}/collab-requests"
    priv = f"/projects/{owner.account.name}/{private.name}/collab-requests"
    m = "app.api.routes.projects.collab_requests"
    with (
        patch(f"{m}.app.projects.get_project", side_effect=get_project),
        patch(f"{m}.messaging.send_email") as send_email,
        patch(f"{m}.settings") as settings,
    ):
        settings.frontend_host = "https://hub.test"
        settings.emails_enabled = True
        # A writer asks the PI, by email, to suggest changes to a document,
        # which emails them a link to it, and it's for their account, since
        # they have that address for sure
        due = (utcnow() + timedelta(days=3)).isoformat()
        resp = client.post(
            pub,
            json={
                "action": "suggest",
                "target_kind": "document",
                "target_path": "paper/paper.qmd",
                "recipient_email": pi.email.upper(),
                "message": "Have a look at the intro",
                "due": due,
            },
            headers=headers[owner.id],
        )
        assert resp.status_code == 200, resp.text
        created = resp.json()
        token = created["token"]
        assert created["url"] == f"https://hub.test/requests#{token}"
        assert created["emailed"] and created["status"] == "pending"
        assert created["recipient_account_name"] == pi.account.name
        assert created["identity"] == "account"
        assert send_email.call_args.kwargs["email_to"].lower() == pi.email
        assert (
            "suggest changes to paper/paper.qmd"
            in (send_email.call_args.kwargs["subject"])
        )
        # Only writers ask, a document needs a path, and anyone can answer
        # only what anyone can read
        resp = client.post(pub, json={}, headers=headers[third.id])
        assert resp.status_code == 403
        resp = client.post(
            pub, json={"target_kind": "document"}, headers=headers[owner.id]
        )
        assert resp.status_code == 400
        resp = client.post(
            priv, json={"identity": "anyone"}, headers=headers[owner.id]
        )
        assert resp.status_code == 400
        # Without signing in, only to comment or view, which can't change
        # what CI runs
        resp = client.post(
            pub, json={"identity": "anyone"}, headers=headers[owner.id]
        )
        assert resp.status_code == 400
        assert resp.json()["detail"] == "Asking to suggest needs sign-in"
        # Its link says what it asks, and why the viewer can't answer it,
        # or, for a suggestion, that they sign in only to submit
        link_token = token
        resp = client.get(
            "/collab-requests/link", headers=with_token(link_token)
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["problem"] is None
        assert resp.json()["sign_in_at_submit"]
        assert resp.json()["message"] == "Have a look at the intro"
        assert resp.json()["created_by"] == owner.account.name
        resp = client.get(
            "/collab-requests/link",
            headers=with_token(link_token, headers[third.id]),
        )
        assert resp.json()["problem"] == "Request is for someone else"
        resp = client.get(
            "/collab-requests/link",
            headers=with_token(link_token, headers[pi.id]),
        )
        assert resp.json()["problem"] is None
        assert (
            client.get(
                "/collab-requests/link", headers=with_token("nope")
            ).status_code
            == 404
        )
        # It's on the PI's list, soonest due first, and the project's
        # requests, for its writers, or those it's for
        resp = client.post(
            pub,
            json={"recipient_email": pi.email, "action": "comment"},
            headers=headers[owner.id],
        )
        later = resp.json()["id"]
        resp = client.get("/user/collab-requests", headers=headers[pi.id])
        assert [r["id"] for r in resp.json()] == [created["id"], later]
        assert resp.json()[0]["project_name"] == public.name
        resp = client.get(pub, headers=headers[owner.id])
        assert {r["id"] for r in resp.json()} == {created["id"], later}
        resp = client.get(pub, headers=headers[pi.id])
        assert len(resp.json()) == 2
        resp = client.get(pub, headers=headers[third.id])
        assert resp.json() == []
        # Accepting it makes it the PI's, in progress
        resp = client.post(
            "/collab-requests/link/acceptance",
            headers=with_token(link_token, headers[pi.id]),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "accepted"
        request = db.get(CollabRequest, uuid.UUID(created["id"]))
        assert request is not None
        db.refresh(request)
        assert request.accepted_by_user_id == pi.id
        resp = client.post(
            "/collab-requests/link/acceptance",
            headers=with_token(link_token, headers[third.id]),
        )
        assert resp.status_code == 409
        # Whoever it's for can mark it completed or decline it, but only
        # its writers cancel or reopen it
        url = f"{pub}/{later}"
        resp = client.patch(
            url, json={"status": "cancelled"}, headers=headers[pi.id]
        )
        assert resp.status_code == 403
        resp = client.patch(
            url, json={"status": "declined"}, headers=headers[pi.id]
        )
        assert resp.json()["status"] == "declined"
        resp = client.patch(
            f"{pub}/{created['id']}",
            json={"status": "completed"},
            headers=headers[pi.id],
        )
        assert resp.json()["status"] == "completed"
        assert resp.json()["completed_by"] == pi.account.name
        resp = client.get("/user/collab-requests", headers=headers[pi.id])
        assert resp.json() == []
        resp = client.get(f"{pub}?status=done", headers=headers[owner.id])
        assert {r["status"] for r in resp.json()} == {"completed", "declined"}
        resp = client.patch(
            url, json={"status": "pending"}, headers=headers[owner.id]
        )
        assert resp.json()["status"] == "pending"
        resp = client.patch(
            url, json={"status": "cancelled"}, headers=headers[owner.id]
        )
        assert (
            client.get(
                "/collab-requests/link", headers=with_token(token)
            ).status_code
            == 200
        )
        # Accepting one on a private project lets the PI read it, but
        # never lowers anyone's access
        resp = client.post(
            priv,
            json={"recipient_email": pi.email, "action": "comment"},
            headers=headers[owner.id],
        )
        priv_token = resp.json()["token"]
        resp = client.post(
            "/collab-requests/link/acceptance",
            headers=with_token(priv_token, headers[pi.id]),
        )
        assert resp.status_code == 200, resp.text
        access = db.get(UserProjectAccess, (pi.id, private.id))
        assert access is not None and access.role_name == "read"
        resp = client.post(
            priv,
            json={"recipient_email": writer.email, "action": "comment"},
            headers=headers[owner.id],
        )
        # The writer's email isn't verified, so it's not for their account
        assert resp.json()["recipient_account_name"] is None
        writer.email_verified_at = utcnow()
        db.add(writer)
        db.commit()
        resp = client.post(
            "/collab-requests/link/acceptance",
            headers=with_token(resp.json()["token"], headers[writer.id]),
        )
        assert resp.status_code == 200, resp.text
        db.expire_all()
        access = db.get(UserProjectAccess, (writer.id, private.id))
        assert access is not None and access.role_name == "write"
        # Expired, it's gone from lists, and its link says so
        request = db.get(CollabRequest, uuid.UUID(created["id"]))
        assert request is not None
        request.status = "accepted"
        request.expires = utcnow() - timedelta(minutes=1)
        db.add(request)
        db.commit()
        resp = client.get(
            "/collab-requests/link",
            headers=with_token(link_token, headers[pi.id]),
        )
        assert resp.json()["problem"] == "Request expired"
        resp = client.get("/user/collab-requests", headers=headers[pi.id])
        assert created["id"] not in [r["id"] for r in resp.json()]
        # With neither a link nor a recipient, it's open to anyone who can
        # read the project, e.g., to let the public comment, but only to
        # comment or suggest, in their forks
        open_post = {"action": "comment", "identity": "anyone", "link": False}
        resp = client.post(pub, json=open_post, headers=headers[owner.id])
        assert resp.status_code == 400
        assert resp.json()["detail"] == "Open requests need GitHub sign-in"
        resp = client.post(
            pub,
            json=open_post | {"identity": "github"},
            headers=headers[owner.id],
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["is_open"] and resp.json()["token"] is None
        open_id = resp.json()["id"]
        assert [r["id"] for r in client.get(pub).json()] == [open_id]
        resp = client.get(pub, headers=headers[third.id])
        assert [r["id"] for r in resp.json()] == [open_id]
        resp = client.post(
            pub,
            json={"action": "edit", "identity": "github", "link": False},
            headers=headers[owner.id],
        )
        assert resp.status_code == 400
        # Sent to an account, it needs no link, and they're notified
        resp = client.post(
            pub,
            json={
                "action": "comment",
                "recipient_account_name": third.account.name,
                "link": False,
            },
            headers=headers[owner.id],
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["url"] is None and resp.json()["notified"]
        assert resp.json()["recipient_account_name"] == third.account.name
        notification = db.exec(
            select(Notification).where(Notification.user_id == third.id)
        ).one()
        assert notification.link == "/collaboration"
        resp = client.get("/user/collab-requests", headers=headers[third.id])
        assert [r["action"] for r in resp.json()] == ["comment"]
        resp = client.get(
            "/user/collab-requests?sent=true", headers=headers[owner.id]
        )
        assert len(resp.json()) == 4


def test_collab_request_invitations(client: TestClient, db: Session) -> None:
    suffix = uuid.uuid4().hex[:8]
    owner = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"owner-{suffix}@example.com",
            password="ownerpassword123",
            account_name=f"owner{suffix}",
            github_username=f"owner{suffix}",
        ),
    )
    project = Project(
        name=f"proj-{suffix}",
        title="Invite Test Project",
        git_repo_url=f"https://github.com/owner{suffix}/proj-{suffix}",
        owner_account_id=owner.account.id,
        owner_account=owner.account,
    )
    db.add(project)
    writer, joiner, late, invitee = (create_random_user(db) for _ in range(4))
    db.add(
        UserProjectAccess(
            user_id=writer.id, project_id=project.id, role_id=ROLE_IDS["write"]
        )
    )
    db.commit()
    headers = {
        user.id: authentication_token_from_email(
            client=client, email=user.email, db=db
        )
        for user in (owner, writer, joiner, late, invitee)
    }
    base = f"/projects/{owner.account.name}/{project.name}"
    url = f"{base}/collab-requests"
    # Only admins invite, i.e., ask for what grants access
    resp = client.post(
        url, json={"action": "comment"}, headers=headers[writer.id]
    )
    assert resp.status_code == 403
    # Or to edit anything, which can go straight to the default branch
    project.is_public = True
    db.add(project)
    db.commit()
    resp = client.post(
        url,
        json={"action": "edit", "target_kind": "path", "target_path": "."},
        headers=headers[writer.id],
    )
    assert resp.status_code == 403
    project.is_public = False
    db.add(project)
    db.commit()
    assert client.get(base, headers=headers[joiner.id]).status_code == 403
    # Asked to edit the project, by a link one person can use, accepting
    # it makes them a collaborator, and opening it again uses nothing
    resp = client.post(
        url,
        json={"action": "edit", "max_uses": 1},
        headers=headers[owner.id],
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["token"]
    link_token = token
    # Its link can be copied again by admins, but not writers, since it
    # grants access
    resp = client.get(url, headers=headers[owner.id])
    assert resp.json()[0]["url"].endswith(f"/requests#{token}")
    resp = client.get(url, headers=headers[writer.id])
    assert resp.json()[0]["url"] is None
    for _ in range(2):
        resp = client.post(
            "/collab-requests/link/acceptance",
            headers=with_token(link_token, headers[joiner.id]),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["use_count"] == 1
    db.expire_all()
    access = db.get(UserProjectAccess, (joiner.id, project.id))
    assert access is not None and access.role_name == "write"
    assert str(access.request_id) == resp.json()["id"]
    assert client.get(base, headers=headers[joiner.id]).status_code == 200
    resp = client.post(
        "/collab-requests/link/acceptance",
        headers=with_token(link_token, headers[late.id]),
    )
    assert resp.status_code == 409
    assert resp.json()["detail"] == "Request used up"
    assert db.get(UserProjectAccess, (late.id, project.id)) is None
    # Cancelled, it can't be accepted
    resp = client.post(url, json={"action": "view"}, headers=headers[owner.id])
    view = resp.json()
    resp = client.patch(
        f"{url}/{view['id']}",
        json={"status": "cancelled"},
        headers=headers[owner.id],
    )
    assert resp.status_code == 200, resp.text
    resp = client.post(
        "/collab-requests/link/acceptance",
        headers=with_token(view["token"], headers[late.id]),
    )
    assert resp.status_code == 409
    assert resp.json()["detail"] == "Request cancelled"
    # For good
    resp = client.patch(
        f"{url}/{view['id']}",
        json={"status": "pending"},
        headers=headers[owner.id],
    )
    assert resp.status_code == 409
    # Sent to an account, with no link, they accept it from their list
    resp = client.post(
        url,
        json={
            "action": "view",
            "recipient_account_name": invitee.account.name,
            "link": False,
        },
        headers=headers[owner.id],
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["token"] is None
    request_id = resp.json()["id"]
    # Not by a writer on their behalf, which would lock them out
    resp = client.patch(
        f"{url}/{request_id}",
        json={"status": "accepted"},
        headers=headers[owner.id],
    )
    assert resp.status_code == 403
    resp = client.patch(
        f"{url}/{request_id}",
        json={"status": "accepted"},
        headers=headers[invitee.id],
    )
    assert resp.status_code == 200, resp.text
    db.expire_all()
    access = db.get(UserProjectAccess, (invitee.id, project.id))
    assert access is not None and access.role_name == "read"
    # Not by anyone else
    resp = client.patch(
        f"{url}/{request_id}",
        json={"status": "accepted"},
        headers=headers[late.id],
    )
    assert resp.status_code == 404


def test_check_request() -> None:
    session: Any = None
    user: Any = SimpleNamespace(
        id=uuid.uuid4(),
        email="pi@example.com",
        email_verified=True,
        github_username=None,
    )
    request: Any = SimpleNamespace(
        action="comment",
        project=SimpleNamespace(is_public=True),
        token_hash="x",
        direction="outbound",
        status="pending",
        expires=None,
        accepted_by_user_id=None,
        identity="anyone",
        recipient_user_id=None,
        recipient_email=None,
        target_kind="project",
        target_path=None,
    )
    # Anyone with the link, anywhere in the project, only to comment or view
    check_request(session, request, None, "data/x.csv")
    request.action = "suggest"
    with pytest.raises(HTTPException, match="Sign in to answer"):
        check_request(session, request, None)
    request.action = "comment"
    # A document's covers its folder, and a folder's what's in it
    request.target_kind = "document"
    request.target_path = "paper/paper.qmd"
    for path in ("paper/paper.qmd", "paper/intro.qmd", "paper/figs/a.png"):
        check_request(session, request, None, path)
    request.target_path = "README.md"
    check_request(session, request, None, "data/x.csv")
    request.target_kind = "path"
    request.target_path = "paper"
    with pytest.raises(HTTPException, match="doesn't cover data/x.csv"):
        check_request(session, request, None, "data/x.csv")
    request.target_kind = "project"
    # For a GitHub account, or a Calkit one with the recipient's address
    request.identity = "github"
    with pytest.raises(HTTPException, match="Sign in to answer"):
        check_request(session, request, None, sign_in_later=True)
    # Or, by a link to comment or suggest, signing in only to submit
    request.identity = "account"
    with pytest.raises(HTTPException, match="Sign in to answer"):
        check_request(session, request, None)
    check_request(session, request, None, sign_in_later=True)
    for key, value in (("action", "edit"), ("project", SimpleNamespace())):
        old = getattr(request, key)
        setattr(request, key, value)
        if key == "project":
            request.project.is_public = False
        with pytest.raises(HTTPException, match="Sign in to answer"):
            check_request(session, request, None, sign_in_later=True)
        setattr(request, key, old)
    request.identity = "github"
    with pytest.raises(HTTPException, match="Sign in with GitHub"):
        check_request(session, request, user)
    request.identity = "verified"
    request.recipient_email = "PI@example.com"
    check_request(session, request, user)
    user.email_verified = False
    with pytest.raises(HTTPException, match="for someone else"):
        check_request(session, request, user)
    # Any account with the link, for one sent to an address
    request.identity = "account"
    check_request(session, request, user)
    # Nothing to save, asked to view
    request.action = "view"
    with pytest.raises(HTTPException, match="Request is to view"):
        check_request(session, request, user, "README.md")
    request.action = "suggest"
    # Not once it's someone else's, inbound, or stopped
    user.email_verified = True
    request.status = "accepted"
    request.accepted_by_user_id = uuid.uuid4()
    with pytest.raises(HTTPException, match="accepted by someone else"):
        check_request(session, request, user)
    request.accepted_by_user_id = user.id
    check_request(session, request, user)
    for change, match in [
        ({"status": "cancelled"}, "Request cancelled"),
        ({"expires": utcnow() - timedelta(seconds=1)}, "Request expired"),
        ({"direction": "inbound"}, "Not a request to answer"),
        (
            {
                "token_hash": None,
                "recipient_email": None,
                "identity": "anyone",
            },
            "Open requests need GitHub sign-in",
        ),
    ]:
        stopped: Any = SimpleNamespace(**vars(request) | change)
        with pytest.raises(HTTPException, match=match):
            check_request(session, stopped, user)
