"""Tests for ``app.api.routes.projects.access``."""

import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import users
from app.api.routes.projects.access import (
    Access,
    get_user_access_for_path,
)
from app.core import utcnow
from app.models import (
    Project,
    ProjectAccessLink,
    ProjectPartAccess,
    UserCreate,
    UserProjectAccess,
)
from app.models.core import ROLE_IDS
from app.tests import authentication_token_from_email, create_random_user


def with_token(
    token: str, headers: dict[str, str] | None = None
) -> dict[str, str]:
    return {"X-Access-Link-Token": token} | (headers or {})


@patch("app.mixpanel.track")
def test_access_links(
    track: MagicMock, client: TestClient, db: Session
) -> None:
    suffix = uuid.uuid4().hex[:8]
    owner = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"owner-{suffix}@example.com",
            password="ownerpassword123",
            account_name=f"owner{suffix}",
        ),
    )
    private = Project(
        name=f"priv{suffix}",
        title="Private",
        git_repo_url=f"https://github.com/o/priv{suffix}",
        owner_account_id=owner.account.id,
        is_public=False,
    )
    db.add(private)
    pi = create_random_user(db)
    pi.email_verified_at = utcnow()
    writer = create_random_user(db)
    third = create_random_user(db)
    db.add(pi)
    db.commit()
    db.add(
        UserProjectAccess(
            user_id=writer.id, project_id=private.id, role_id=ROLE_IDS["write"]
        )
    )
    db.commit()
    headers = {
        user.id: authentication_token_from_email(
            client=client, email=user.email, db=db
        )
        for user in (owner, pi, writer, third)
    }
    base = f"/projects/{owner.account.name}/{private.name}"
    m = "app.api.routes.projects.access"
    settings = MagicMock(frontend_host="https://hub.test", emails_enabled=True)
    with (
        patch("app.projects._resolve_github_collaborator_access"),
        patch(f"{m}.messaging.send_email") as send_email,
        patch(f"{m}.settings", settings),
        patch(f"{m}.app.projects.share_project_google_files") as share,
    ):
        # Only admins invite, i.e., grant a role, or make links anyone can
        # use on a private project, which let them read it
        invite = {"role": "write", "recipient_email": "new@example.com"}
        resp = client.post(
            f"{base}/access-links", json=invite, headers=headers[writer.id]
        )
        assert resp.status_code == 403
        resp = client.post(
            f"{base}/access-links",
            json={
                "identity": "anyone",
                "part_access": [{"target_path": "paper/a.qmd"}],
            },
            headers=headers[writer.id],
        )
        assert resp.status_code == 403
        # Nor, on a public one, links for suggesting outside a fork, which
        # put a branch in its repo, or for comments from someone not signed
        # in that skip review; its other links are a writer's to make, and
        # one an admin made that they couldn't isn't theirs to copy
        private.is_public = True
        db.add(private)
        db.commit()
        for who, identity, action, in_fork, trusted, status in (
            (writer, "anyone", "suggest", False, False, 403),
            (writer, "account", "suggest", False, False, 403),
            (writer, "anyone", "comment", False, True, 403),
            (writer, "anyone", "comment", False, False, 200),
            (writer, "account", "comment", False, True, 200),
            (writer, "account", "suggest", True, False, 200),
            (owner, "anyone", "suggest", False, False, 200),
        ):
            resp = client.post(
                f"{base}/access-links",
                json={
                    "identity": identity,
                    "part_access": [
                        {
                            "target_path": "paper/a.qmd",
                            "action": action,
                            "in_fork": in_fork,
                            "trusted": trusted,
                        }
                    ],
                },
                headers=headers[who.id],
            )
            assert resp.status_code == status, resp.text
        resp = client.get(f"{base}/access-links", headers=headers[writer.id])
        assert [
            (lk["created_by"] == owner.account.name, lk["url"] is None)
            for lk in resp.json()
        ] == [(True, True), (False, False), (False, False), (False, False)]
        for made in db.exec(
            select(ProjectAccessLink).where(
                ProjectAccessLink.project_id == private.id
            )
        ).all():
            db.delete(made)
        private.is_public = False
        db.add(private)
        db.commit()
        assert (
            client.post(
                f"{base}/access-links", json={}, headers=headers[owner.id]
            ).status_code
            == 400
        )
        # A role needs someone signed in to grant it to
        resp = client.post(
            f"{base}/access-links",
            json=invite | {"identity": "anyone"},
            headers=headers[owner.id],
        )
        assert resp.status_code == 400
        # Inviting by a link emails it, which can be copied again by admins,
        # but not writers, since it grants access
        resp = client.post(
            f"{base}/access-links",
            json=invite | {"max_uses": 1, "expires_days": 7},
            headers=headers[owner.id],
        )
        assert resp.status_code == 200, resp.text
        created = resp.json()
        assert created["emailed"] and created["role"] == "write"
        token = created["url"].split("#", 1)[1]
        assert created["url"] == f"https://hub.test/links#{token}"
        assert send_email.call_args.kwargs["email_to"] == "new@example.com"
        assert (
            "invited you to collaborate"
            in (send_email.call_args.kwargs["subject"])
        )
        resp = client.get(f"{base}/access-links", headers=headers[writer.id])
        assert [lk["url"] for lk in resp.json()] == [None]
        resp = client.get(f"{base}/access-links", headers=headers[third.id])
        assert resp.status_code == 403
        # Whoever has it sees what it gives, signing in to use it
        resp = client.get("/access-links/current", headers=with_token(token))
        assert resp.status_code == 200, resp.text
        assert resp.json()["needs_sign_in"] and not resp.json()["is_public"]
        assert resp.json()["recipient_email"] is None
        assert resp.json()["problem"] == "Sign in to continue"
        assert (
            client.get(
                "/access-links/current", headers=with_token("nope")
            ).status_code
            == 404
        )
        # Using it makes them a collaborator, once, and again changes
        # nothing, so opening it again doesn't use it up
        for _ in range(2):
            resp = client.post(
                "/access-links/current/uses",
                headers=with_token(token, headers[third.id]),
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["use_count"] == 1
        access = db.get(UserProjectAccess, (third.id, private.id))
        assert access is not None and access.role_id == ROLE_IDS["write"]
        assert access.invited_by_user_id == owner.id
        assert str(access.link_id) == created["id"]
        assert share.call_count == 1
        # Nor does it undo an admin lowering or removing what it gave
        for role_id in [ROLE_IDS["read"], None]:
            access.role_id = role_id
            db.add(access)
            db.commit()
            resp = client.post(
                "/access-links/current/uses",
                headers=with_token(token, headers[third.id]),
            )
            assert resp.status_code == 200, resp.text
            db.refresh(access)
            assert access.role_id == role_id
        access.role_id = ROLE_IDS["write"]
        db.add(access)
        db.commit()
        # Used up, it grants no one else
        resp = client.post(
            "/access-links/current/uses",
            headers=with_token(token, headers[pi.id]),
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "Link used up"
        # Never lowering anyone's access
        read_link = client.post(
            f"{base}/access-links",
            json={"role": "read"},
            headers=headers[owner.id],
        ).json()
        read_token = read_link["url"].split("#", 1)[1]
        resp = client.post(
            "/access-links/current/uses",
            headers=with_token(read_token, headers[writer.id]),
        )
        assert resp.status_code == 200, resp.text
        db.expire_all()
        access = db.get(UserProjectAccess, (writer.id, private.id))
        assert access is not None and access.role_id == ROLE_IDS["write"]
        # Nor a collaborator's on its GitHub repo, which a role outranks
        collaborator = create_random_user(db)
        headers[collaborator.id] = authentication_token_from_email(
            client=client, email=collaborator.email, db=db
        )
        db.add(
            UserProjectAccess(
                user_id=collaborator.id,
                project_id=private.id,
                github_access="write",
            )
        )
        db.commit()
        resp = client.post(
            "/access-links/current/uses",
            headers=with_token(read_token, headers[collaborator.id]),
        )
        assert resp.status_code == 200, resp.text
        db.expire_all()
        access = db.get(UserProjectAccess, (collaborator.id, private.id))
        assert access is not None and access.role_id is None
        # Revoked, by whoever made it or an admin, it does nothing
        resp = client.patch(
            f"{base}/access-links/{read_link['id']}",
            json={"revoked": True},
            headers=headers[owner.id],
        )
        assert resp.status_code == 200 and resp.json()["revoked"]
        resp = client.get(
            "/access-links/current", headers=with_token(read_token)
        )
        assert resp.json()["problem"] == "Link revoked"
        # And says nothing of what it was for
        assert resp.json()["part_access"] == []
        assert resp.json()["recipient_name"] is None
        resp = client.post(
            "/access-links/current/uses",
            headers=with_token(read_token, headers[pi.id]),
        )
        assert resp.status_code == 409
        resp = client.get(
            f"{base}/access-links?revoked=true", headers=headers[owner.id]
        )
        assert [lk["id"] for lk in resp.json()] == [read_link["id"]]
        # A personal link to comment on a document, for someone without an
        # account, lets them read the private project, with no sign-in
        resp = client.post(
            f"{base}/access-links",
            json={
                "identity": "anyone",
                "recipient_name": "Dr. P",
                "recipient_email": "p@example.com",
                "send_email": False,
                "part_access": [
                    {
                        "target_path": "paper/a.qmd",
                        "action": "comment",
                        "trusted": True,
                    }
                ],
            },
            headers=headers[owner.id],
        )
        assert resp.status_code == 200, resp.text
        assert not resp.json()["emailed"]
        part_token = resp.json()["url"].split("#", 1)[1]
        assert client.get(base).status_code == 403
        resp = client.get(base, headers=with_token(part_token))
        assert resp.status_code == 200, resp.text
        assert resp.json()["current_user_access"] == "read"
        resp = client.get(
            "/access-links/current", headers=with_token(part_token)
        )
        assert resp.json()["problem"] is None
        assert not resp.json()["needs_sign_in"]
        assert resp.json()["part_access"][0]["trusted"]
        # Which says what they can do where, as whoever it's for
        here = f"{base}/part-access/current"
        resp = client.get(
            f"{here}?path=paper/fig.png", headers=with_token(part_token)
        )
        assert resp.status_code == 200, resp.text
        current = resp.json()
        assert (current["action"], current["trusted"], current["via"]) == (
            "comment",
            True,
            "link",
        )
        assert current["personal"] and current["recipient_name"] == "Dr. P"
        resp = client.get(
            f"{here}?path=data/x.csv", headers=with_token(part_token)
        )
        assert resp.json()["action"] is None
        resp = client.get(f"{here}?path=x", headers=headers[writer.id])
        assert resp.json()["via"] == "writer"
        # Not another project's
        other = Project(
            name=f"other{suffix}",
            title="Other",
            git_repo_url=f"https://github.com/o/other{suffix}",
            owner_account_id=owner.account.id,
        )
        db.add(other)
        db.commit()
        resp = client.get(
            f"/projects/{owner.account.name}/{other.name}",
            headers=with_token(part_token),
        )
        assert resp.status_code == 403
        # Or once it's expired
        link = db.exec(
            select(ProjectAccessLink).where(
                ProjectAccessLink.project_id == private.id,
                ProjectAccessLink.recipient_name == "Dr. P",
            )
        ).one()
        link.expires = utcnow() - timedelta(days=1)
        db.add(link)
        db.commit()
        assert client.get(
            base, headers=with_token(part_token)
        ).status_code == (403)
        # Someone signed in keeps its access without it once they use it,
        # and reads the private project
        link.expires = None
        db.add(link)
        db.commit()
        resp = client.post(
            "/access-links/current/uses",
            headers=with_token(part_token, headers[pi.id]),
        )
        assert resp.status_code == 200, resp.text
        grants = db.exec(
            select(ProjectPartAccess).where(ProjectPartAccess.user_id == pi.id)
        ).all()
        assert [(g.target_path, g.action, g.trusted) for g in grants] == [
            ("paper/a.qmd", "comment", True)
        ]
        resp = client.get(f"{base}/part-access", headers=headers[owner.id])
        assert [g["account_name"] for g in resp.json()] == [pi.account.name]
        # Their comments stay trusted though they could suggest too, as
        # anyone signed in with GitHub can
        pi.account.github_name = f"gh{suffix}"
        db.add(pi.account)
        db.commit()
        resp = client.get(f"{here}?path=paper/a.qmd", headers=headers[pi.id])
        assert (resp.json()["action"], resp.json()["trusted"]) == (
            "suggest",
            True,
        )
        # Taken back by an admin
        resp = client.delete(
            f"{base}/part-access/{grants[0].id}", headers=headers[owner.id]
        )
        assert resp.status_code == 200, resp.text
        assert (
            client.get(f"{base}/part-access", headers=headers[owner.id]).json()
            == []
        )
        # A link that lets its holder change something never lasts
        # forever, in case it leaks, while one that only shows something may
        resp = client.post(
            f"{base}/access-links",
            json={"part_access": [{"target_path": "paper/a.qmd"}]},
            headers=headers[owner.id],
        )
        assert resp.status_code == 200, resp.text
        lasts = datetime.fromisoformat(resp.json()["expires"]) - utcnow()
        assert timedelta(days=29) < lasts <= timedelta(days=30)
        resp = client.post(
            f"{base}/access-links",
            json={
                "part_access": [
                    {"target_path": "paper/a.qmd", "action": "view"}
                ]
            },
            headers=headers[owner.id],
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["expires"] is None
        # One whose suggestions go in a fork is for someone signed in
        fork_access = {
            "part_access": [
                {
                    "target_path": "paper/a.qmd",
                    "action": "suggest",
                    "in_fork": True,
                }
            ]
        }
        resp = client.post(
            f"{base}/access-links",
            json=fork_access | {"identity": "anyone"},
            headers=headers[owner.id],
        )
        assert resp.status_code == 400
        resp = client.post(
            f"{base}/access-links", json=fork_access, headers=headers[owner.id]
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["part_access"][0]["in_fork"]
        fork_link_id = resp.json()["id"]
        # Used signed in, it's still for a fork
        fourth = create_random_user(db)
        headers[fourth.id] = authentication_token_from_email(
            client=client, email=fourth.email, db=db
        )
        fork_token = resp.json()["url"].split("#", 1)[1]
        resp = client.post(
            "/access-links/current/uses",
            headers=with_token(fork_token, headers[fourth.id]),
        )
        assert resp.status_code == 200, resp.text
        db.expire_all()
        grant = db.exec(
            select(ProjectPartAccess).where(
                ProjectPartAccess.user_id == fourth.id,
                ProjectPartAccess.project_id == private.id,
            )
        ).one()
        assert grant.in_fork and grant.action == "suggest"
        # Revoked, what they kept by using it goes too, and reading the
        # private project, which came with it
        assert client.get(base, headers=headers[fourth.id]).status_code == 200
        resp = client.patch(
            f"{base}/access-links/{fork_link_id}",
            json={"revoked": True},
            headers=headers[owner.id],
        )
        assert resp.status_code == 200, resp.text
        db.expire_all()
        assert not db.exec(
            select(ProjectPartAccess).where(
                ProjectPartAccess.user_id == fourth.id
            )
        ).all()
        assert client.get(base, headers=headers[fourth.id]).status_code == 403
        # One with a number of uses gives nothing to someone signed in who
        # opens it once they're taken
        resp = client.post(
            f"{base}/access-links",
            json={
                "identity": "anyone",
                "max_uses": 1,
                "part_access": [{"target_path": "paper/a.qmd"}],
            },
            headers=headers[owner.id],
        )
        once_token = resp.json()["url"].split("#", 1)[1]
        resp = client.post(
            "/access-links/current/uses",
            headers=with_token(once_token, headers[fourth.id]),
        )
        assert resp.status_code == 200, resp.text
        fifth = create_random_user(db)
        headers[fifth.id] = authentication_token_from_email(
            client=client, email=fifth.email, db=db
        )
        for user, action, problem in (
            (fourth, "comment", None),
            (fifth, None, "Link used up"),
        ):
            resp = client.get(
                f"{here}?path=paper/a.qmd",
                headers=with_token(once_token, headers[user.id]),
            )
            assert resp.status_code == 200, resp.text
            assert (resp.json()["action"], resp.json()["problem"]) == (
                action,
                problem,
            )
        # Only so many made for email addresses in a day
        with patch(f"{m}.MAX_EMAILED_LINKS_PER_DAY", 1):
            resp = client.post(
                f"{base}/access-links",
                json=invite | {"send_email": False},
                headers=headers[owner.id],
            )
            assert resp.status_code == 429
        # No link makes an admin, and one made before that could is held
        # to write
        resp = client.post(
            f"{base}/access-links",
            json={"role": "admin"},
            headers=headers[owner.id],
        )
        assert resp.status_code == 422
        resp = client.post(
            f"{base}/access-links",
            json={"role": "read"},
            headers=headers[owner.id],
        )
        old = db.get(ProjectAccessLink, uuid.UUID(resp.json()["id"]))
        assert old is not None
        old.role_id = ROLE_IDS["admin"]
        db.add(old)
        db.commit()
        resp = client.post(
            "/access-links/current/uses",
            headers=with_token(
                resp.json()["url"].split("#", 1)[1], headers[fourth.id]
            ),
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["role"] == "write"
        db.expire_all()
        access = db.get(UserProjectAccess, (fourth.id, private.id))
        assert access is not None and access.role_id == ROLE_IDS["write"]
    # A project with access granted to parts of it can be deleted
    db.delete(db.get(Project, private.id))
    db.commit()
    assert not db.exec(
        select(ProjectPartAccess).where(
            ProjectPartAccess.project_id == private.id
        )
    ).all()
    # What was done is counted, for those who agreed to analytics
    assert {c.args[1] for c in track.call_args_list} >= {
        "Created access link",
        "Used access link",
    }


def test_get_access(db: Session) -> None:
    project_id = uuid.uuid4()
    project = Project(
        id=project_id, name="p", title="P", owner_account_id=uuid.uuid4()
    )
    project.current_user_access = "owner"
    project.public_collab = "off"
    # Everything for a writer, trusted
    access = get_user_access_for_path(db, project, None, "a.qmd")
    assert (access.action, access.trusted, access.via) == (
        "edit",
        True,
        "writer",
    )
    # Nothing otherwise, saying why
    project.current_user_access = "read"
    access = get_user_access_for_path(db, project, None, "a.qmd")
    assert access.action is None and access.problem == "Sign in to continue"
    assert not access.allows("view")
    # The public, signed in with GitHub, comment or suggest in their forks,
    # which a project lets them unless it's set not to
    assert (
        Project(
            name="p", title="P", owner_account_id=uuid.uuid4()
        ).public_collab
        == "suggest"
    )
    user: Any = SimpleNamespace(id=uuid.uuid4(), github_username=None)
    project.public_collab = "suggest"
    assert get_user_access_for_path(db, project, user).action is None
    user.github_username = "gh"
    access = get_user_access_for_path(db, project, user)
    assert access.allows("suggest") and not access.allows("edit")
    assert access.in_fork and not access.trusted
    assert Access(action="suggest", via="link", fork=True).in_fork
    assert not Access(action="suggest", via="link").in_fork
    # A grant on a document covers the files in its folder, and a folder's
    # what's in it, or, at the top, everything
    grant = ProjectPartAccess(
        project_id=project_id, target_kind="document", target_path="p/a.qmd"
    )
    assert grant.covers_path("p/a.qmd") and grant.covers_path("p/fig.png")
    assert not grant.covers_path("data/x.csv") and grant.covers_path(None)
    grant.target_path = "a.qmd"
    assert grant.covers_path("data/x.csv")
    grant = ProjectPartAccess(
        project_id=project_id, target_kind="path", target_path="figs"
    )
    assert grant.covers_path("figs") and grant.covers_path("figs/a.png")
    assert not grant.covers_path("figsx/a.png")
    grant = ProjectPartAccess(project_id=project_id, target_kind="project")
    assert grant.covers_path("anything")
