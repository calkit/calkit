"""Tests for ``app.api.routes.projects.todos``."""

import uuid
from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from sqlmodel import Session, col, select

from app import users
from app.api.routes.projects.todos import (
    get_writable_clause,
    split_issue_body,
)
from app.core import utcnow
from app.models import (
    Notification,
    Project,
    ProjectAccessLink,
    ProjectComment,
    ProjectPartAccess,
    Release,
    ReleaseComment,
    Todo,
    TodoReply,
    UserCreate,
    UserProjectAccess,
)
from app.models.core import ROLE_IDS, ProjectFormerLocation
from app.tests import authentication_token_from_email, create_random_user


@patch("app.mixpanel.track")
def test_todos(track: MagicMock, client: TestClient, db: Session) -> None:
    def call_github(method: str, path: str, token: str, **kwargs: Any) -> Any:
        github_calls.append((method, path, kwargs.get("json")))
        if method == "POST":
            return MagicMock(ok=True, json=lambda: {"number": 9, "id": 77})
        if path.endswith("/comments"):
            return MagicMock(ok=True, json=lambda: issue_comments)
        listed = [] if path.endswith("/pulls") else github_issues
        return MagicMock(ok=True, json=lambda: listed)

    github_calls: list[tuple[str, str, Any]] = []
    issue_comments: list[dict[str, Any]] = [
        {"id": 77, "url": "c/77", "body": "On it", "created_at": "2030-01-01"},
        {
            "id": 78,
            "url": "c/78",
            "user": {"login": "octo"},
            "body": "From GitHub",
            "created_at": "2030-01-02T00:00:00Z",
        },
    ]
    github_issues: list[dict[str, Any]] = [
        {"number": 5, "title": "Newer", "user": {}},
        {
            "number": 3,
            "title": "Fix axis",
            "body": "Units",
            "user": {},
            "created_at": "2026-01-02T03:04:05Z",
            "updated_at": "2026-01-03T00:00:00Z",
        },
        {"number": 4, "title": "A PR", "pull_request": {}, "user": {}},
    ]
    suffix = uuid.uuid4().hex[:8]
    owner = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"owner-{suffix}@example.com",
            password="ownerpassword123",
            account_name=f"owner{suffix}",
        ),
    )
    project = Project(
        name=f"priv{suffix}",
        title="Todos",
        git_repo_url=f"https://github.com/o/priv{suffix}",
        owner_account_id=owner.account.id,
        is_public=False,
    )
    db.add(project)
    # A writer, a PI with a verified email who can't read it yet, and
    # someone else
    writer = create_random_user(db)
    pi = create_random_user(db)
    pi.email_verified_at = utcnow()
    third = create_random_user(db)
    db.add(pi)
    db.commit()
    db.add(
        UserProjectAccess(
            user_id=writer.id, project_id=project.id, role_id=ROLE_IDS["write"]
        )
    )
    # The PI's is a row with no role, e.g., one since taken away
    db.add(UserProjectAccess(user_id=pi.id, project_id=project.id))
    db.commit()
    headers = {
        user.id: authentication_token_from_email(
            client=client, email=user.email, db=db
        )
        for user in (owner, writer, pi, third)
    }
    base = f"/projects/{owner.account.name}/{project.name}/todos"
    settings = MagicMock(frontend_host="https://hub.test", emails_enabled=True)
    access = "app.api.routes.projects.access"
    with (
        patch("app.projects._resolve_github_collaborator_access"),
        patch(f"{access}.messaging.send_email") as send_email,
        patch(f"{access}.settings", settings),
        patch("app.api.routes.projects.todos.settings", settings),
    ):
        # A writer makes one for themselves, on what may not exist yet
        resp = client.post(
            base,
            json={
                "title": "Write conclusion",
                "target_kind": "section",
                "target_path": "/paper/paper.tex",
                "target_key": "conclusion",
            },
            headers=headers[writer.id],
        )
        assert resp.status_code == 200, resp.text
        own = resp.json()
        assert own["number"] == 1 and own["target_path"] == "paper/paper.tex"
        assert own["assignee"] is None and own["creator_account_name"] == (
            writer.account.name
        )
        assert not own["emailed"] and not send_email.called
        # Asking the PI, who can't read it, to comment on the paper grants
        # that, which only admins do, and reading the project, notifying
        # and emailing them
        due = (utcnow() + timedelta(days=3)).isoformat()
        ask = {
            "title": "Review intro",
            "body": "Mostly the first section",
            "due": due,
            "target_kind": "section",
            "target_path": "paper/paper.tex",
            "target_key": "intro",
            "assignee_account_name": pi.account.name,
            "grant": "comment",
        }
        resp = client.post(base, json=ask, headers=headers[writer.id])
        assert resp.status_code == 403
        resp = client.post(base, json=ask, headers=headers[owner.id])
        assert resp.status_code == 200, resp.text
        review = resp.json()
        assert review["assignee_account_name"] == pi.account.name
        assert review["emailed"] and review["notified"]
        assert send_email.call_args.kwargs["email_to"] == pi.email
        assert (
            "asked you to: Review intro"
            in (send_email.call_args.kwargs["subject"])
        )
        grant = db.exec(
            select(ProjectPartAccess).where(ProjectPartAccess.user_id == pi.id)
        ).one()
        assert (grant.target_kind, grant.target_path, grant.action) == (
            "document",
            "paper/paper.tex",
            "comment",
        )
        assert not grant.trusted and str(grant.todo_id) == review["id"]
        row = db.get(UserProjectAccess, (pi.id, project.id))
        assert row is not None and row.role_id == ROLE_IDS["read"]
        notification = db.exec(
            select(Notification).where(Notification.user_id == pi.id)
        ).one()
        assert notification.link.endswith(f"todo?todo={review['number']}")
        # Someone without an account gets a personal link to it, emailed,
        # trusted by default, expiring, with no sign-up
        resp = client.post(
            base,
            json=ask
            | {
                "assignee_account_name": None,
                "assignee_email": "prof@example.com",
                "assignee_name": "Prof\nCo-authored-by: X <x@y.z>",
            },
            headers=headers[owner.id],
        )
        assert resp.status_code == 200, resp.text
        personal = resp.json()
        assert personal["assignee"] == "prof@example.com"
        assert personal["has_link"] and personal["emailed"]
        token = personal["link_url"].split("#", 1)[1]
        assert send_email.call_args.kwargs["html_content"].count(token)
        link = db.exec(
            select(ProjectAccessLink).where(
                ProjectAccessLink.todo_id == uuid.UUID(personal["id"])
            )
        ).one()
        assert link.recipient_name == "Prof Co-authored-by: X <x@y.z>"
        assert link.identity == "anyone" and link.expires is not None
        assert link.part_access[0].trusted
        assert not link.part_access[0].in_fork
        # What they make through it that's still waiting here is theirs to
        # see, by the link alone
        waiting = Todo(
            project_id=project.id,
            number=99,
            kind="comment",
            body="Hm",
            comment_state="pending",
            link_id=link.id,
        )
        db.add(waiting)
        db.commit()
        by_link = {"X-Access-Link-Token": token}
        assert client.get(f"{base}/99", headers=by_link).status_code == 200
        assert (
            client.get(f"{base}/99", headers=headers[pi.id]).status_code == 404
        )
        db.delete(waiting)
        db.commit()
        # Unless their suggestions are to go in a fork of their own, which
        # needs them signed in, and trusts them less; the link can be made
        # without emailing it
        send_email.reset_mock()
        resp = client.post(
            base,
            json=ask
            | {
                "assignee_account_name": None,
                "assignee_email": "postdoc@example.com",
                "grant": "suggest",
                "in_fork": True,
                "send_email": False,
            },
            headers=headers[owner.id],
        )
        assert resp.status_code == 200, resp.text
        forked = resp.json()
        assert forked["link_url"] and not forked["emailed"]
        assert not send_email.called
        link = db.exec(
            select(ProjectAccessLink).where(
                ProjectAccessLink.todo_id == uuid.UUID(forked["id"])
            )
        ).one()
        assert link.identity == "account"
        assert link.part_access[0].in_fork and not link.part_access[0].trusted
        # A link anyone can use for it, which needs access to give
        resp = client.post(
            base,
            json={"title": "Comments?", "link": True},
            headers=headers[owner.id],
        )
        assert resp.status_code == 400
        resp = client.post(
            base,
            json={
                "title": "Comments?",
                "link": True,
                "grant": "comment",
                "target_path": "paper/paper.tex",
            },
            headers=headers[owner.id],
        )
        assert resp.status_code == 200, resp.text
        anyone = resp.json()
        assert anyone["assignee"] == "Anyone with link"
        # Which only admins make on a private project, whoever it's
        # assigned to
        resp = client.post(
            base,
            json={
                "title": "Comments?",
                "link": True,
                "grant": "comment",
                "target_path": "paper/paper.tex",
                "assign_self": True,
            },
            headers=headers[writer.id],
        )
        assert resp.status_code == 403
        # Nor, on a public one, does a writer email someone a link to
        # suggest without signing in, or make one for anyone
        project.is_public = True
        db.add(project)
        db.commit()
        for who in ({"assignee_email": "new@example.com"}, {"link": True}):
            resp = client.post(
                base,
                json={
                    "title": "Edits?",
                    "grant": "suggest",
                    "target_path": "paper/a.qmd",
                }
                | who,
                headers=headers[writer.id],
            )
            assert resp.status_code == 403, resp.text
        project.is_public = False
        db.add(project)
        db.commit()
        # Someone who can't write asks the writers, granting nothing
        resp = client.post(
            base,
            json={
                "title": "Other fit",
                "assignee_account_name": writer.account.name,
            },
            headers=headers[pi.id],
        )
        assert resp.status_code == 403
        resp = client.post(
            base,
            json={
                "title": "Other fit",
                "target_kind": "stage",
                "target_key": "fit",
            },
            headers=headers[pi.id],
        )
        assert resp.status_code == 200, resp.text
        fit = resp.json()
        assert (
            client.post(
                base, json={"title": "x"}, headers=headers[third.id]
            ).status_code
            == 403
        )
        # Anyone who can read the project sees its to-dos
        resp = client.get(base, headers=headers[pi.id])
        assert [t["number"] for t in resp.json()] == [
            fit["number"],
            anyone["number"],
            forked["number"],
            personal["number"],
            review["number"],
            own["number"],
        ]
        # For you: the PI's to do; the writers', for those unassigned, but
        # not those sent to a link, which only whoever sent them follows
        resp = client.get("/user/todos", headers=headers[pi.id])
        assert [t["number"] for t in resp.json()] == [review["number"]]
        assert resp.json()[0]["needs_user"]
        resp = client.get("/user/todos", headers=headers[writer.id])
        assert [t["number"] for t in resp.json()] == [
            fit["number"],
            own["number"],
        ]
        resp = client.get("/user/todos?view=sent", headers=headers[owner.id])
        assert {t["number"] for t in resp.json()} == {
            review["number"],
            personal["number"],
            forked["number"],
            anyone["number"],
        }
        # Soonest due first
        assert resp.json()[0]["due"] is not None
        # The PI asks a question, passing the turn back to the owner, who
        # answers, passing it back
        url = f"{base}/{review['number']}"
        resp = client.post(
            f"{url}/replies",
            json={"body": "Which intro?"},
            headers=headers[pi.id],
        )
        assert resp.status_code == 200, resp.text
        told = db.exec(
            select(Notification)
            .where(Notification.user_id == owner.id)
            .order_by(col(Notification.created).desc())
        ).first()
        assert told is not None and pi.account.name in told.message
        assert " replied: " in told.message
        resp = client.get("/user/todos", headers=headers[owner.id])
        assert review["number"] in [t["number"] for t in resp.json()]
        assert client.get("/user/todos", headers=headers[pi.id]).json() == []
        # A board, which shows done ones too, has the same open ones
        for user, theirs in ((owner, True), (pi, False)):
            resp = client.get(
                "/user/todos?view=for-you&status=all", headers=headers[user.id]
            )
            assert (
                review["number"] in [t["number"] for t in resp.json()]
            ) == theirs
        resp = client.post(
            f"{url}/replies",
            json={"body": "Section 1"},
            headers=headers[owner.id],
        )
        resp = client.get("/user/todos", headers=headers[pi.id])
        assert [t["number"] for t in resp.json()] == [review["number"]]
        resp = client.get(f"{url}/replies", headers=headers[third.id])
        assert resp.status_code == 403
        resp = client.get(f"{url}/replies", headers=headers[writer.id])
        assert [r["body"] for r in resp.json()] == [
            "Which intro?",
            "Section 1",
        ]
        assert resp.json()[0]["account_name"] == pi.account.name
        # Done, replying so, which only whoever can closes
        resp = client.post(
            f"{url}/replies",
            json={"body": "Done", "status": "done"},
            headers=headers[pi.id],
        )
        assert resp.status_code == 200, resp.text
        resp = client.get(url, headers=headers[owner.id])
        assert resp.json()["status"] == "done" and resp.json()["closed"]
        assert resp.json()["n_replies"] == 3
        resp = client.get("/user/todos?status=closed", headers=headers[pi.id])
        assert [t["number"] for t in resp.json()] == [review["number"]]
        # Reopened by whoever made it, and reminded once a day at most
        resp = client.patch(
            url, json={"status": "open"}, headers=headers[owner.id]
        )
        assert resp.json()["status"] == "open"
        resp = client.post(f"{url}/reminder", headers=headers[pi.id])
        assert resp.status_code == 403
        resp = client.post(f"{url}/reminder", headers=headers[owner.id])
        assert resp.status_code == 200, resp.text
        assert resp.json()["reminded"]
        assert send_email.call_args.kwargs["subject"].startswith("Reminder: ")
        resp = client.post(f"{url}/reminder", headers=headers[owner.id])
        assert resp.status_code == 429
        # A personal link's recipient is reminded with their link again
        resp = client.post(
            f"{base}/{personal['number']}/reminder", headers=headers[owner.id]
        )
        assert resp.status_code == 200, resp.text
        assert send_email.call_args.kwargs["email_to"] == "prof@example.com"
        assert token in send_email.call_args.kwargs["html_content"]
        # Only writers reassign, and only to someone who can read it
        fit_url = f"{base}/{fit['number']}"
        resp = client.patch(
            fit_url,
            json={"assignee_account_name": writer.account.name},
            headers=headers[pi.id],
        )
        assert resp.status_code == 403
        resp = client.patch(
            fit_url,
            json={"assignee_account_name": third.account.name},
            headers=headers[owner.id],
        )
        assert resp.status_code == 409
        resp = client.patch(
            fit_url,
            json={"assignee_account_name": writer.account.name},
            headers=headers[owner.id],
        )
        assert resp.json()["assignee_account_name"] == writer.account.name
        # Someone else can't change one, and only its maker or an admin
        # deletes one
        resp = client.patch(
            fit_url, json={"status": "done"}, headers=headers[third.id]
        )
        assert resp.status_code == 403
        assert client.delete(
            fit_url, headers=headers[writer.id]
        ).status_code == (403)
        assert (
            client.delete(fit_url, headers=headers[pi.id]).status_code == 200
        )
        assert client.get(fit_url, headers=headers[pi.id]).status_code == 404
        # One's link stops with it
        resp = client.post(
            base,
            json={
                "title": "Gone soon",
                "link": True,
                "grant": "comment",
                "target_path": "paper/paper.tex",
            },
            headers=headers[owner.id],
        )
        gone = resp.json()
        assert (
            client.delete(
                f"{base}/{gone['number']}", headers=headers[owner.id]
            ).status_code
            == 200
        )
        gone_token = gone["link_url"].split("#", 1)[1]
        resp = client.get(
            "/access-links/current",
            headers={"X-Access-Link-Token": gone_token},
        )
        assert resp.json()["problem"] == "Link revoked"
        # A collaborator on the GitHub repo, given no role here, writes, so
        # the writers' to-dos are theirs too, unlike an org's plain member
        collaborator = create_random_user(db)
        db.add(
            UserProjectAccess(
                user_id=collaborator.id,
                project_id=project.id,
                github_access="write",
            )
        )
        db.commit()
        for user, writes in ((collaborator, True), (third, False)):
            found = db.exec(
                select(Project.id).where(
                    Project.id == project.id, get_writable_clause(user)
                )
            ).all()
            assert bool(found) == writes
        # Made for oneself, it's theirs, without telling them so
        resp = client.post(
            base,
            json={"title": "Mine", "assign_self": True},
            headers=headers[owner.id],
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["assignee_account_name"] == owner.account.name
        assert not resp.json()["notified"] and not resp.json()["emailed"]
        # It waits in the backlog, and moves across a board's lanes, which
        # say whose turn it is and whether it's done
        mine = resp.json()
        assert mine["lane"] == "backlog"
        for lane, status, waiting_on in (
            ("in_progress", "open", "assignee"),
            ("awaiting", "open", "creator"),
            ("done", "done", "creator"),
            ("ready", "open", "assignee"),
        ):
            resp = client.patch(
                f"{base}/{mine['number']}",
                json={"lane": lane},
                headers=headers[owner.id],
            )
            assert resp.status_code == 200, resp.text
            moved = resp.json()
            assert moved["lane"] == lane
            assert (moved["status"], moved["waiting_on"]) == (
                status,
                waiting_on,
            )
        # Sent by email to someone who signs up with it later, it's theirs
        resp = client.post(
            base,
            json={
                "title": "Later",
                "assignee_email": f"later-{suffix}@example.com",
            },
            headers=headers[owner.id],
        )
        assert resp.status_code == 200, resp.text
        later = create_random_user(db)
        later.email = f"later-{suffix}@example.com"
        later.email_verified_at = utcnow()
        db.add(later)
        db.add(
            UserProjectAccess(
                user_id=later.id,
                project_id=project.id,
                role_id=ROLE_IDS["read"],
            )
        )
        db.commit()
        later_headers = authentication_token_from_email(
            client=client, email=later.email, db=db
        )
        resp = client.get("/user/todos", headers=later_headers)
        assert [t["title"] for t in resp.json()] == ["Later"]
        assert resp.json()[0]["has_access"]
        db.expire_all()
        todo = db.exec(select(Todo).where(Todo.title == "Later")).one()
        assert todo.assignee_user_id == later.id
        # Still listed once they've lost access, but not theirs to change
        later_url = f"{base}/{todo.number}"
        row = db.get(UserProjectAccess, (later.id, project.id))
        assert row is not None
        db.delete(row)
        db.commit()
        resp = client.get("/user/todos", headers=later_headers)
        assert [(t["title"], t["has_access"]) for t in resp.json()] == [
            ("Later", False)
        ]
        resp = client.patch(
            later_url, json={"lane": "in_progress"}, headers=later_headers
        )
        assert resp.status_code == 403
        # GitHub issues are listed as to-dos, for writers, without the pull
        # requests among them, and kept in step both ways
        routes = "app.api.routes.projects"
        with (
            patch(f"{routes}.todos._github_token_for_repo", return_value="t"),
            patch(
                f"{routes}.suggestions._github_token_for_repo",
                return_value="t",
            ),
            patch("app.github.call_api", call_github),
            patch(f"{routes}.todos.ISSUES_TTL_SECONDS", 0),
            patch(f"{routes}.todos.ISSUE_LAG_SECONDS", -1),
        ):
            resp = client.get(base, headers=headers[owner.id])
            from_issues = [t for t in resp.json() if t["issue_number"]]
            assert [t["title"] for t in from_issues] == ["Newer", "Fix axis"]
            # Numbered and dated in the order they were made there
            from_issues = from_issues[::-1]
            assert from_issues[0]["number"] < from_issues[1]["number"]
            assert from_issues[0]["created"].startswith("2026-01-02T03:04:05")
            assert from_issues[0]["body"] == "Units"
            assert from_issues[0]["issue_url"] == (
                f"https://github.com/o/priv{suffix}/issues/3"
            )
            # Listed again, they aren't made again
            resp = client.get(base, headers=headers[owner.id])
            assert len([t for t in resp.json() if t["issue_number"]]) == 2
            # Done here closes it there
            number = from_issues[0]["number"]
            resp = client.patch(
                f"{base}/{number}",
                json={"status": "done"},
                headers=headers[owner.id],
            )
            assert resp.status_code == 200, resp.text
            method, path, sent = github_calls[-1]
            assert (method, path) == (
                "PATCH",
                f"/repos/o/priv{suffix}/issues/3",
            )
            # With its details at the end of its body, which GitHub hides
            assert sent["state"] == "closed" and sent["title"] == "Fix axis"
            assert sent["body"].startswith("Units\n\n<!-- calkit-todo {")
            assert split_issue_body(sent["body"])[0] == "Units"
            assert split_issue_body(sent["body"])[1]["stage"] == "backlog"
            # A plain one made here is made there too, and linked to it,
            # but not a request, whose access is only here
            resp = client.post(
                base,
                json={"title": "Refit", "body": "With weights"},
                headers=headers[owner.id],
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["issue_number"] == 9
            method, path, sent = github_calls[-1]
            assert (method, path) == ("POST", f"/repos/o/priv{suffix}/issues")
            assert sent["title"] == "Refit"
            assert split_issue_body(sent["body"])[0] == "With weights"
            n_calls = len(github_calls)
            resp = client.post(
                base,
                json={
                    "title": "Check it",
                    "target_kind": "path",
                    "target_path": "a.qmd",
                    "grant": "comment",
                    "link": True,
                },
                headers=headers[owner.id],
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["issue_number"] is None
            assert not [c for c in github_calls[n_calls:] if c[0] == "POST"]
            # Nor one a reader asks for, which only writers put there, and
            # which a project taking nothing from its readers refuses
            reader = create_random_user(db)
            db.add(
                UserProjectAccess(
                    user_id=reader.id,
                    project_id=project.id,
                    role_id=ROLE_IDS["read"],
                )
            )
            db.commit()
            reads = authentication_token_from_email(
                client=client, email=reader.email, db=db
            )
            resp = client.post(
                base, json={"title": "Another fit?"}, headers=reads
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["issue_number"] is None
            assert not [c for c in github_calls[n_calls:] if c[0] == "POST"]
            project.public_collab = "off"
            db.add(project)
            db.commit()
            resp = client.post(base, json={"title": "And more"}, headers=reads)
            assert resp.status_code == 403, resp.text
            project.public_collab = "suggest"
            db.add(project)
            db.commit()
            # An email it was sent to is told only to writers
            for who, shown in (
                (reads, "Someone by email"),
                (headers[owner.id], "postdoc@example.com"),
            ):
                resp = client.get(f"{base}?status=all", headers=who)
                assert [
                    t["assignee"]
                    for t in resp.json()
                    if t["number"] == forked["number"]
                ] == [shown]
            # Deleting one closes its issue, so it isn't read back as new
            resp = client.post(
                base, json={"title": "Drop me"}, headers=headers[owner.id]
            )
            dropped = resp.json()
            assert dropped["issue_number"] == 9
            resp = client.delete(
                f"{base}/{dropped['number']}", headers=headers[owner.id]
            )
            assert resp.status_code == 200, resp.text
            method, path, sent = github_calls[-1]
            assert (method, path) == (
                "PATCH",
                f"/repos/o/priv{suffix}/issues/9",
            )
            assert sent["state"] == "closed"
            # A writer's reply goes to its issue too, and to the thread
            # the issue was made from, e.g., a figure's comment
            newer = f"{base}/{from_issues[1]['number']}"
            thread = ProjectComment(
                project_id=project.id,
                user_id=owner.id,
                comment="Bigger labels",
                artifact_type="figure",
                artifact_path="fig.png",
                external_url=f"https://github.com/o/priv{suffix}/issues/5",
            )
            db.add(thread)
            db.commit()
            resp = client.post(
                f"{newer}/replies",
                json={"body": "On it"},
                headers=headers[owner.id],
            )
            assert resp.status_code == 200, resp.text
            method, path, sent = github_calls[-1]
            assert (method, path) == (
                "POST",
                f"/repos/o/priv{suffix}/issues/5/comments",
            )
            assert sent["body"].endswith("On it")
            db.expire_all()
            in_thread = db.exec(
                select(ProjectComment).where(
                    ProjectComment.parent_id == thread.id
                )
            ).all()
            assert [c.comment for c in in_thread] == ["On it"]
            # Listed with those made there, each once
            resp = client.get(f"{newer}/replies", headers=headers[owner.id])
            assert [(r["author"], r["body"]) for r in resp.json()] == [
                (owner.account.name, "On it"),
                ("octo", "From GitHub"),
            ]
            # Marked done without a reply, nothing is said there, and its
            # thread is resolved
            n_calls = len(github_calls)
            resp = client.post(
                f"{newer}/replies",
                json={"status": "done"},
                headers=headers[owner.id],
            )
            assert resp.status_code == 200, resp.text
            assert resp.json() is None
            assert [c[0] for c in github_calls[n_calls:]] == ["PATCH"]
            resp = client.get(f"{newer}/replies", headers=headers[owner.id])
            assert len(resp.json()) == 2
            db.expire_all()
            assert all(
                c.resolved is not None
                for c in db.exec(
                    select(ProjectComment).where(
                        ProjectComment.project_id == project.id
                    )
                ).all()
            )
            # Reopening the thread where it is reopens the to-do
            with patch(
                f"{routes}.core._github_token_for_repo", return_value=None
            ):
                resp = client.patch(
                    f"/projects/{owner.account.name}/{project.name}"
                    f"/comments/{thread.id}",
                    json={"resolved": False},
                    headers=headers[owner.id],
                )
            assert resp.status_code == 200, resp.text
            resp = client.get(newer, headers=headers[owner.id])
            assert resp.json()["status"] == "open"
            assert (
                client.post(
                    f"{newer}/replies", json={}, headers=headers[owner.id]
                ).status_code
                == 422
            )
            # Open there still, e.g., reopened, it's open here again
            resp = client.get(base, headers=headers[owner.id])
            assert number in [t["number"] for t in resp.json()]
            # Closed there, it's done here
            github_issues.clear()
            resp = client.get(base, headers=headers[owner.id])
            assert number not in [t["number"] for t in resp.json()]
    # What was done is counted, for those who agreed to analytics
    assert {c.args[1] for c in track.call_args_list} >= {
        "Created to-do",
        "Replied to to-do",
        "Updated to-do",
    }


@patch("app.mixpanel.track")
def test_monorepo_todos(
    _track: MagicMock, client: TestClient, db: Session
) -> None:
    import importlib.util
    from pathlib import Path

    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    def call_github(method: str, path: str, token: str, **kwargs: Any) -> Any:
        github_calls.append((method, path, kwargs.get("json")))
        if method == "POST" and path.endswith("/issues"):
            body = kwargs.get("json") or {}
            next_num = max((i["number"] for i in github_issues), default=0) + 1
            created = {
                "number": next_num,
                "title": body["title"],
                "body": body.get("body"),
                "html_url": f"https://github.com/{upstream}/issues/{next_num}",
                "user": {},
            }
            github_issues.append(created)
            return MagicMock(ok=True, json=lambda: created)
        if path.endswith("/pulls"):
            return MagicMock(ok=True, json=lambda: [])
        return MagicMock(ok=True, json=lambda: list(github_issues))

    suffix = uuid.uuid4().hex[:8]
    owner = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"mono-{suffix}@example.com",
            password="ownerpassword123",
            account_name=f"mono{suffix}",
        ),
    )
    upstream = f"o/mono{suffix}"
    repo_url = f"https://github.com/{upstream}"
    root = Project(
        name=f"root{suffix}",
        title="Root",
        git_repo_url=repo_url,
        owner_account_id=owner.account.id,
        is_public=False,
    )
    neighbor = Project(
        name=f"sub{suffix}",
        title="Example",
        git_repo_url=repo_url,
        path="examples/quarto",
        owner_account_id=owner.account.id,
        is_public=False,
    )
    db.add(root)
    db.add(neighbor)
    db.flush()
    nested = Project(
        subproject_name="decisions",
        superproject_id=root.id,
        title="Decisions",
        git_repo_url=repo_url,
        path="decisions",
        owner_account_id=owner.account.id,
        is_public=False,
    )
    # A rootless monorepo with two subfolder projects
    rootless_url = f"https://github.com/o/rootless{suffix}"
    sub_a = Project(
        name=f"a{suffix}",
        title="Sub A",
        git_repo_url=rootless_url,
        path="a",
        owner_account_id=owner.account.id,
        is_public=False,
    )
    sub_b = Project(
        name=f"b{suffix}",
        title="Sub B",
        git_repo_url=rootless_url,
        path="b",
        owner_account_id=owner.account.id,
        is_public=False,
    )
    # A single project living in a subfolder of its own repo
    sole_url = f"https://github.com/o/sole{suffix}"
    sole = Project(
        name=f"sole{suffix}",
        title="Sole",
        git_repo_url=sole_url,
        path="sub",
        owner_account_id=owner.account.id,
        is_public=False,
    )
    db.add_all([nested, sub_a, sub_b, sole])
    db.commit()
    headers = authentication_token_from_email(
        client=client, email=owner.email, db=db
    )
    github_calls: list[tuple[str, str, Any]] = []
    github_issues: list[dict[str, Any]] = [
        {
            "number": 10,
            "title": "Repo issue",
            "body": "Affects root",
            "html_url": f"https://github.com/{upstream}/issues/10",
            "user": {},
        },
        {
            "number": 11,
            "title": "Figure comment on example",
            "body": "Fix legend",
            "html_url": f"https://github.com/{upstream}/issues/11",
            "user": {},
        },
    ]
    # Issue 11 came from a comment on the neighbor subfolder project
    db.add(
        ProjectComment(
            project_id=neighbor.id,
            user_id=owner.id,
            comment="Fix legend",
            artifact_type="figure",
            artifact_path="fig.png",
            external_url=f"https://github.com/{upstream}/issues/11",
        )
    )
    db.commit()
    root_url = f"/projects/{owner.account.name}/{root.name}/todos"
    neighbor_url = f"/projects/{owner.account.name}/{neighbor.name}/todos"
    nested_url = f"/projects/{owner.account.name}/{nested.address}/todos"
    sub_a_url = f"/projects/{owner.account.name}/{sub_a.name}/todos"
    sub_b_url = f"/projects/{owner.account.name}/{sub_b.name}/todos"
    sole_url_api = f"/projects/{owner.account.name}/{sole.name}/todos"
    routes = "app.api.routes.projects"
    with (
        patch("app.projects._resolve_github_collaborator_access"),
        patch(f"{routes}.todos._github_token_for_repo", return_value="t"),
        patch(
            f"{routes}.suggestions._github_token_for_repo", return_value="t"
        ),
        patch("app.github.call_api", call_github),
        patch(f"{routes}.todos.ISSUES_TTL_SECONDS", 0),
        patch(f"{routes}.todos.ISSUE_LAG_SECONDS", -1),
    ):
        # Nested subproject with no issues or comments gets none of the repo's
        resp = client.get(nested_url, headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json() == []
        # Root lists first: takes repo issue 10, skips neighbor's comment
        # issue 11
        resp = client.get(root_url, headers=headers)
        assert resp.status_code == 200, resp.text
        assert [t["issue_number"] for t in resp.json()] == [10]
        # Neighbor lists: imports only its own comment issue 11, not repo
        # issue 10
        resp = client.get(neighbor_url, headers=headers)
        assert resp.status_code == 200, resp.text
        assert [
            (t["issue_number"], t["target_path"]) for t in resp.json()
        ] == [(11, "fig.png")]
        # Plain todo created on neighbor mirrors to GitHub with its folder
        # path, stays on neighbor, and is not duplicated on root
        resp = client.post(
            neighbor_url,
            json={"title": "Update report", "body": "New section"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        sub_todo = resp.json()
        assert sub_todo["issue_number"] == 12
        _, details = split_issue_body(github_issues[-1]["body"])
        assert details["path"] == "examples/quarto"
        resp = client.get(root_url, headers=headers)
        assert [t["issue_number"] for t in resp.json()] == [10]
        # Edits to neighbor's issue sync on neighbor
        github_issues[-1]["title"] = "Update report v2"
        resp = client.get(neighbor_url, headers=headers)
        by_issue = {t["issue_number"]: t for t in resp.json()}
        assert sorted(by_issue) == [11, 12]
        assert by_issue[12]["title"] == "Update report v2"
        # Rootless monorepo: the oldest project imports unlinked repo issues,
        # and a plain todo made on one is not duplicated on the other
        assert client.get(sub_b_url, headers=headers).json() == []
        resp = client.get(sub_a_url, headers=headers)
        assert {t["issue_number"] for t in resp.json()} == {10, 11, 12}
        resp = client.post(
            sub_a_url, json={"title": "Only A"}, headers=headers
        )
        assert resp.status_code == 200, resp.text
        resp = client.get(sub_a_url, headers=headers)
        assert [t["title"] for t in resp.json()].count("Only A") == 1
        assert client.get(sub_b_url, headers=headers).json() == []
        # Single subfolder project still imports its repo's unlinked issues,
        # and those with the path of a folder with no project (12 and 13)
        resp = client.get(sole_url_api, headers=headers)
        assert {t["issue_number"] for t in resp.json()} == {10, 11, 12, 13}
        # Global /user/todos lists each monorepo issue once, on its own project
        resp = client.get("/user/todos", headers=headers)
        mono_todos = [
            (t["project_name"], t["issue_number"])
            for t in resp.json()
            if t["project_name"] in (root.name, neighbor.name, nested.address)
        ]
        assert sorted(mono_todos) == sorted(
            [(root.name, 10), (neighbor.name, 11), (neighbor.name, 12)]
        )
        # Issues 14 and 15 are from the neighbor's comments, but the root
        # imported them first, and 15 has a to-do under it there; 16 is from a
        # comment on the neighbor's release; 17's folder has no project; and
        # 18's folder is the neighbor's, and 20's was before it was moved,
        # which has no to-do for them yet
        github_issues[:] = [i for i in github_issues if i["number"] != 13]
        for number, body in (
            (14, "Fix ticks"),
            (15, "Fix units"),
            (16, "Clarify methods"),
            (17, 'Old\n\n<!-- calkit-todo {"path": "gone"} -->'),
            (18, 'New\n\n<!-- calkit-todo {"path": "examples/quarto"} -->'),
            (20, 'New\n\n<!-- calkit-todo {"path": "examples/old"} -->'),
        ):
            github_issues.append(
                {
                    "number": number,
                    "title": f"Issue {number}",
                    "body": body,
                    "html_url": f"{repo_url}/issues/{number}",
                    "user": {},
                }
            )
        taken = Todo(
            project_id=root.id, number=30, title="Issue 14", issue_number=14
        )
        kept = Todo(
            project_id=root.id, number=31, title="Issue 15", issue_number=15
        )
        release = Release(
            project_id=neighbor.id, created_by_user_id=owner.id, name="v1"
        )
        moved = ProjectFormerLocation(
            project_id=neighbor.id, path="examples/old"
        )
        db.add_all([taken, kept, release, moved])
        db.flush()
        db.add(TodoReply(todo_id=taken.id, user_id=owner.id, body="On it"))
        db.add(
            Todo(
                project_id=root.id,
                number=32,
                title="Under 15",
                parent_id=kept.id,
            )
        )
        for number in (14, 15):
            db.add(
                ProjectComment(
                    project_id=neighbor.id,
                    user_id=owner.id,
                    comment="Fix",
                    artifact_type="figure",
                    artifact_path=f"fig{number}.png",
                    external_url=f"{repo_url}/issues/{number}",
                )
            )
        db.add(
            ReleaseComment(
                release_id=release.id,
                comment="Clarify methods",
                external_url=f"{repo_url}/issues/16",
            )
        )
        db.commit()
        for _ in range(2):
            resp = client.get(root_url, headers=headers)
            root_issues = {t["issue_number"] for t in resp.json()}
            resp = client.get(neighbor_url, headers=headers)
            by_issue = {t["issue_number"]: t for t in resp.json()}
        assert root_issues == {10, 15, 17, None}
        assert set(by_issue) == {11, 12, 14, 16, 18, 20}
        assert by_issue[14]["target_path"] == "fig14.png"
        db.refresh(taken)
        assert taken.project_id == neighbor.id
        assert [r.body for r in taken.replies] == ["On it"]
    # Verify the deduplication migration cleans up duplicate issues/PRs and
    # mis-imported subfolder PRs while keeping hub-created suggestions and
    # comment-linked issues on their owning subfolder projects
    dup_root_pr = Todo(
        project_id=root.id,
        number=50,
        kind="suggestion",
        title="Matlab auto dependencies",
        branch="matlab-deps",
        repo=upstream,
        pr_number=75,
        suggestion_state="submitted",
    )
    dup_sub_pr = Todo(
        project_id=neighbor.id,
        number=50,
        kind="suggestion",
        title="Matlab auto dependencies",
        branch="matlab-deps",
        repo=upstream,
        pr_number=75,
        # An imported one gets its commits when it's opened
        commit_shas=["def456"],
        suggestion_state="submitted",
    )
    orphan_sub_pr = Todo(
        project_id=neighbor.id,
        number=51,
        kind="suggestion",
        title="Only imported on subfolder",
        branch="other-branch",
        repo=upstream,
        pr_number=76,
        commit_shas=["def457"],
        suggestion_state="submitted",
    )
    hub_sub_pr = Todo(
        project_id=neighbor.id,
        number=52,
        kind="suggestion",
        title="Made on hub for subfolder",
        branch="calkit/changes/52-abcdef0",
        repo=upstream,
        pr_number=77,
        commit_shas=["abc123"],
        suggestion_state="submitted",
    )
    dup_root_for_hub_sub_pr = Todo(
        project_id=root.id,
        number=52,
        kind="suggestion",
        title="Made on hub for subfolder",
        branch="calkit/changes/52-abcdef0",
        repo=upstream,
        pr_number=77,
        commit_shas=["abc123"],
        suggestion_state="submitted",
    )
    rootless_prs = [
        Todo(
            project_id=project.id,
            number=50 + pr_number,
            kind="suggestion",
            title="Made on GitHub",
            branch=f"branch-{pr_number}",
            repo="o/rootless",
            pr_number=pr_number,
            suggestion_state="submitted",
        )
        for project, pr_number in ((sub_b, 5), (sub_a, 5), (sub_a, 6))
    ]
    # GitHub's times, which imported issues have, are whole seconds
    imported = utcnow().replace(microsecond=0)
    hub_sub_issue = Todo(
        project_id=neighbor.id,
        number=54,
        title="Made on hub for subfolder",
        issue_number=19,
        created=imported + timedelta(microseconds=900_000),
    )
    dup_root_for_hub_sub_issue = Todo(
        project_id=root.id,
        number=54,
        title="Made on hub for subfolder",
        issue_number=19,
        created=imported,
    )
    dup_sub_issue = Todo(
        project_id=neighbor.id,
        number=53,
        title="Repo issue",
        issue_number=10,
        created=imported,
    )
    dup_root_comment_issue = Todo(
        project_id=root.id,
        number=53,
        title="Figure comment on example",
        issue_number=11,
    )
    db.add_all(
        [
            dup_root_pr,
            dup_sub_pr,
            orphan_sub_pr,
            hub_sub_pr,
            dup_root_for_hub_sub_pr,
            *rootless_prs,
            hub_sub_issue,
            dup_root_for_hub_sub_issue,
            dup_sub_issue,
            dup_root_comment_issue,
        ]
    )
    db.flush()
    db.add(
        TodoReply(
            todo_id=dup_root_for_hub_sub_issue.id,
            user_id=owner.id,
            body="Reply on copy",
        )
    )
    db.commit()
    hub_sub_issue_id = hub_sub_issue.id
    mig_path = (
        Path(__file__).resolve().parents[4]
        / "alembic"
        / "versions"
        / "9f3e7c1b4d82_deduplicate_monorepo_github_todos.py"
    )
    spec = importlib.util.spec_from_file_location("dedup_mig", mig_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    ctx = MigrationContext.configure(db.connection())
    with Operations.context(ctx):
        mod.upgrade()
    db.commit()
    db.expire_all()
    remaining_prs = {
        (t.project_id, t.pr_number)
        for t in db.exec(
            select(Todo).where(
                col(Todo.project_id).in_([root.id, neighbor.id]),
                col(Todo.pr_number).is_not(None),
            )
        ).all()
    }
    assert remaining_prs == {(root.id, 75), (neighbor.id, 77)}
    rootless_left = db.exec(
        select(Todo.project_id, Todo.pr_number).where(
            col(Todo.project_id).in_([sub_a.id, sub_b.id]),
            col(Todo.pr_number).is_not(None),
        )
    ).all()
    assert {tuple(r) for r in rootless_left} == {(sub_a.id, 5), (sub_a.id, 6)}
    remaining_issues = [
        (t.project_id, t.issue_number)
        for t in db.exec(
            select(Todo).where(
                col(Todo.project_id).in_([root.id, neighbor.id]),
                col(Todo.issue_number).is_not(None),
            )
        ).all()
    ]
    assert sorted(remaining_issues) == sorted(
        [(root.id, n) for n in (10, 15, 17)]
        + [(neighbor.id, n) for n in (11, 12, 14, 16, 18, 19, 20)]
    )
    # The one made on the hub is kept, with the reply to its copy
    hub_kept = db.get(Todo, hub_sub_issue_id)
    assert hub_kept is not None
    assert [r.body for r in hub_kept.replies] == ["Reply on copy"]
