"""Tests for ``app.api.routes.projects.comment_todos``."""

import base64
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import users
from app.models import Project, Todo, UserCreate
from app.tests import authentication_token_from_email, create_random_user


@patch("app.mixpanel.track")
def test_comment_todos(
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
    project = Project(
        name=f"r{suffix}",
        title="Comment todos",
        git_repo_url=f"https://github.com/o/r{suffix}",
        owner_account_id=owner.account.id,
        is_public=True,
        path="sub",
    )
    db.add(project)
    guest = create_random_user(db)
    db.commit()
    db.refresh(project)
    # Just enough of GitHub's contents API, keeping what's committed
    files = {"sub/paper/a.qmd": "---\ntitle: A\n---\n\nIntro here.\n"}
    commits: list[dict[str, Any]] = []

    def fake_github(
        method: str, path: str, token: str, **kwargs: Any
    ) -> SimpleNamespace:
        repo_path = path.split("/contents/", 1)[1]
        if method == "GET":
            if repo_path not in files:
                return SimpleNamespace(ok=False, status_code=404)
            content = base64.b64encode(files[repo_path].encode()).decode()
            return SimpleNamespace(
                ok=True,
                status_code=200,
                json=lambda: {
                    "encoding": "base64",
                    "content": content,
                    "sha": "s",
                },
            )
        body = kwargs["json"]
        files[repo_path] = base64.b64decode(body["content"]).decode()
        commits.append(body | {"token": token})
        sha = f"c{len(commits)}"
        return SimpleNamespace(
            ok=True, status_code=200, json=lambda: {"commit": {"sha": sha}}
        )

    m = "app.api.routes.projects.comment_todos"
    base = f"/projects/{owner.account.name}/{project.name}/todos"
    settings = MagicMock(
        frontend_host="https://hub.test", emails_enabled=False
    )
    with (
        patch("app.projects._resolve_github_collaborator_access"),
        patch("app.api.routes.projects.access.settings", settings),
        patch("app.api.routes.projects.todos.settings", settings),
        patch("app.github.call_api", fake_github),
        patch("app.github.get_app_write_token", return_value="app-token"),
        patch(f"{m}._github_token_for_repo", return_value="owner-token"),
        patch(f"{m}.expire_shared_read_clone"),
    ):
        headers = authentication_token_from_email(
            client=client, email=owner.email, db=db
        )
        guest_headers = authentication_token_from_email(
            client=client, email=guest.email, db=db
        )
        # The owner asks for comments through a link anyone can use, and
        # from a PI through a personal one
        ask = {
            "title": "Comments on intro",
            "target_kind": "document",
            "target_path": "paper/a.qmd",
            "grant": "comment",
        }
        resp = client.post(base, json=ask | {"link": True}, headers=headers)
        assert resp.status_code == 200, resp.text
        anyone = resp.json()
        anyone_link = {"X-Access-Link-Token": anyone["link_url"].split("#")[1]}
        resp = client.post(
            base,
            json=ask
            | {"assignee_email": "pi@example.com", "assignee_name": "Dr. P"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        personal = resp.json()
        pi_link = {"X-Access-Link-Token": personal["link_url"].split("#")[1]}
        body = {
            "doc_path": "paper/a.qmd",
            "path": "paper/a.qmd",
            "text": "Run `r 1` here",
            "line": 5,
            "highlight": "here",
            "author_name": "Ann\nCo-authored-by: X <x@y.z>",
            "author_email": "ann@example.com",
        }
        # Without access, nothing, even on a public project
        resp = client.post(f"{base}/comments", json=body)
        assert resp.status_code == 403
        resp = client.post(
            f"{base}/comments", json=body, headers=guest_headers
        )
        assert resp.status_code == 403
        # Anyone with the link comments, theirs by a secret, pending, which
        # no one else sees but writers, answering the ask, and for its
        # maker to address
        resp = client.post(f"{base}/comments", json=body, headers=anyone_link)
        assert resp.status_code == 200, resp.text
        created = resp.json()
        secret = created["secret"]
        assert secret and created["mine"] and created["kind"] == "comment"
        assert created["comment_state"] == "pending"
        assert created["parent_number"] == anyone["number"]
        assert created["assignee_account_name"] == owner.account.name
        assert created["creator"] == (
            "Ann Co-authored-by: X <x@y.z> (not signed in)"
        )
        assert created["highlight"] == "here"
        mine = anyone_link | {"X-Todo-Secret": secret}
        resp = client.post(
            f"{base}/comments",
            json=body | {"text": "Also", "line": None},
            headers=mine,
        )
        assert resp.status_code == 200 and resp.json()["secret"] is None
        also = resp.json()
        resp = client.get(f"{base}?kind=comment&mine=true", headers=mine)
        assert len(resp.json()) == 2
        assert client.get(f"{base}?kind=comment").json() == []
        # Only where it's asked
        resp = client.post(
            f"{base}/comments",
            json=body | {"path": "run.py"},
            headers=anyone_link,
        )
        assert resp.status_code == 409
        resp = client.post(
            f"{base}/comments",
            json=body | {"path": "other/b.qmd"},
            headers=anyone_link,
        )
        assert resp.status_code == 403
        # Withdrawn by whoever made it, so it's never in the history
        assert client.delete(
            f"{base}/{also['number']}", headers=mine
        ).status_code == (200)
        # The PI's goes straight into the source, committed by the hub's App,
        # crediting them as a co-author, and stays open, to address
        resp = client.post(
            f"{base}/comments",
            json=body | {"text": "Nice", "highlight": None},
            headers=pi_link,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["comment_state"] == "in_source"
        assert (
            resp.json()["creator"] == "Dr. P" and resp.json()["secret"] is None
        )
        assert resp.json()["status"] == "open" and resp.json()["thread_id"]
        assert commits[-1]["token"] == "app-token"
        assert commits[-1]["message"] == (
            "Comment on paper/a.qmd\n\nCo-authored-by: Dr. P <pi@example.com>"
        )
        assert f'id="{resp.json()["thread_id"]}"' in files[
            "sub/paper/a.qmd"
        ] or (resp.json()["thread_id"] in files["sub/paper/a.qmd"])
        # It's everyone's to see, as is the guest's own
        resp = client.get(f"{base}?kind=comment&mine=true", headers=pi_link)
        assert [t["creator"] for t in resp.json()] == ["Dr. P"]
        # Claimed by the guest once they sign in
        resp = client.post(
            f"{base}/comments/claim", headers=mine | guest_headers
        )
        assert resp.status_code == 200 and len(resp.json()) == 1
        assert resp.json()[0]["creator_account_name"] == guest.account.name
        # Writers see what's pending, and only they accept
        resp = client.get(f"{base}?kind=comment", headers=headers)
        pending = [t for t in resp.json() if t["comment_state"] == "pending"]
        assert [t["number"] for t in pending] == [created["number"]]
        resp = client.post(
            f"{base}/comments/acceptance",
            json={"numbers": [created["number"]]},
            headers=guest_headers,
        )
        assert resp.status_code == 403
        # Accepted, the hub writes it, escaped, where its text is now, even
        # if it moved, committed as the writer, crediting who made it
        files["sub/paper/a.qmd"] = files["sub/paper/a.qmd"].replace(
            "Intro here.", "New first.\n\nIntro here."
        )
        resp = client.post(
            f"{base}/comments/acceptance",
            json={"numbers": [created["number"]]},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["n_accepted"] == 1
        text = files["sub/paper/a.qmd"]
        assert "Intro [!! here][>> Run ˋr 1ˋ here]" in text, text
        assert "`" not in text and "ann@example.com" not in text
        assert commits[-1]["token"] == "owner-token"
        assert commits[-1]["message"].startswith(
            "Accept comments on paper/a.qmd\n\n"
        )
        assert f"Suggested-by: {guest.account.name}" in commits[-1]["message"]
        resp = client.get(f"{base}/{created['number']}", headers=headers)
        assert resp.json()["comment_state"] == "in_source"
        assert resp.json()["status"] == "open"
        # Rejected, it's dismissed, never written
        resp = client.post(f"{base}/comments", json=body, headers=anyone_link)
        reject = resp.json()["number"]
        n_commits = len(commits)
        resp = client.patch(
            f"{base}/{reject}",
            json={"status": "done"},
            headers=headers,
        )
        assert resp.status_code == 409
        resp = client.patch(
            f"{base}/{reject}", json={"status": "dismissed"}, headers=headers
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["comment_state"] == "rejected"
        assert len(commits) == n_commits
        # Done once addressed
        resp = client.patch(
            f"{base}/{created['number']}",
            json={"status": "done"},
            headers=headers,
        )
        assert resp.json()["status"] == "done"
        db.expire_all()
        todo = db.exec(
            select(Todo).where(
                Todo.project_id == project.id, Todo.number == reject
            )
        ).one()
        assert todo.guest_email == "ann@example.com"
    # What was done is counted, for those who agreed to analytics
    assert {c.args[1] for c in track.call_args_list} >= {
        "Accepted document comments",
        "Posted document comment",
    }
