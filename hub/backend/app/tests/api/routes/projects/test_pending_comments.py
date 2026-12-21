"""Tests for ``app.api.routes.projects.pending_comments``."""

import base64
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import users
from app.models import CollabRequest, PendingComment, Project, UserCreate
from app.security import hash_refresh_token
from app.tests import authentication_token_from_email, create_random_user


def test_pending_comments(client: TestClient, db: Session) -> None:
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
        title="Pending comments",
        git_repo_url=f"https://github.com/o/r{suffix}",
        owner_account_id=owner.account.id,
        is_public=True,
        path="sub",
    )
    db.add(project)
    guest = create_random_user(db)
    db.commit()
    db.refresh(project)

    def make_request(**kwargs: Any) -> str:
        token = uuid.uuid4().hex
        db.add(
            CollabRequest(
                project_id=project.id,
                created_by_user_id=owner.id,
                token_hash=hash_refresh_token(token),
                target_kind="document",
                target_path="paper/a.qmd",
                **kwargs,
            )
        )
        db.commit()
        return token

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
        commits.append(body)
        sha = f"c{len(commits)}"
        return SimpleNamespace(
            ok=True, status_code=200, json=lambda: {"commit": {"sha": sha}}
        )

    m = "app.api.routes.projects.pending_comments"
    base = f"/projects/{owner.account.name}/{project.name}/pending-comments"
    with (
        patch(
            "app.api.routes.projects.change_sets.app.projects.get_project",
            return_value=project,
        ),
        patch(f"{m}._call_github", fake_github),
        patch(f"{m}._github_token_for_repo", return_value="owner-token"),
        patch(f"{m}.expire_shared_read_clone"),
    ):
        headers = authentication_token_from_email(
            client=client, email=owner.email, db=db
        )
        guest_headers = authentication_token_from_email(
            client=client, email=guest.email, db=db
        )
        project.current_user_access = "read"
        # Anyone with a link to comment leaves one, theirs by a secret,
        # which no one else sees but writers
        token = make_request(identity="anyone", action="comment")
        body = {
            "doc_path": "paper/a.qmd",
            "path": "paper/a.qmd",
            "text": "Run `r 1` here",
            "line": 5,
            "highlight": "here",
            "request_token": token,
            "author_name": "Ann\nCo-authored-by: X <x@y.z>",
            "author_email": "ann@example.com",
        }
        resp = client.post(base, json=body)
        assert resp.status_code == 200, resp.text
        created = resp.json()
        secret = created["secret"]
        assert secret and created["mine"]
        assert (
            created["author"]
            == "Ann Co-authored-by: X <x@y.z> (not signed in)"
        )
        mine = {"X-Pending-Comment-Secret": secret}
        resp = client.post(
            base, json=body | {"text": "Also", "line": None}, headers=mine
        )
        assert resp.status_code == 200 and resp.json()["secret"] is None
        assert len(client.get(base, headers=mine).json()) == 2
        assert client.get(base).json() == []
        # Only where it's asked, and not for a request to view
        resp = client.post(base, json=body | {"path": "run.py"})
        assert resp.status_code == 409
        view = make_request(identity="anyone", action="view")
        resp = client.post(base, json=body | {"request_token": view})
        assert resp.status_code == 409
        # Made before signing in for one needing an account, it's sent once
        # they sign in
        account = make_request(identity="account", action="comment")
        resp = client.post(base, json=body | {"request_token": account})
        assert resp.status_code == 200, resp.text
        later = {"X-Pending-Comment-Secret": resp.json()["secret"]}
        project.current_user_access = "owner"
        assert len(client.get(base, headers=headers).json()) == 2
        resp = client.get("/user/pending-comments/to-review", headers=headers)
        assert [(g["doc_path"], g["n_comments"]) for g in resp.json()] == [
            ("paper/a.qmd", 2)
        ]
        project.current_user_access = "read"
        resp = client.post(f"{base}/claim", headers=guest_headers | later)
        assert resp.status_code == 200 and len(resp.json()) == 1
        project.current_user_access = "owner"
        listed = client.get(base, headers=headers).json()
        assert len(listed) == 3
        assert listed[-1]["author"] == guest.account.name
        # Writers reject, deleting it, and only they accept
        resp = client.delete(f"{base}/{listed[1]['id']}", headers=headers)
        assert resp.status_code == 200, resp.text
        project.current_user_access = "read"
        resp = client.post(
            f"{base}/acceptance",
            json={"ids": [listed[0]["id"]]},
            headers=guest_headers,
        )
        assert resp.status_code == 403
        # Accepted, the hub writes it, escaped, where its text is now, even
        # if it moved, committed as the writer, crediting who made it
        files["sub/paper/a.qmd"] = (
            "---\ntitle: A\n---\n\nNew first.\n\nIntro here.\n"
        )
        project.current_user_access = "owner"
        resp = client.post(
            f"{base}/acceptance",
            json={"ids": [listed[0]["id"], listed[2]["id"]]},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["n_accepted"] == 2
        text = files["sub/paper/a.qmd"]
        assert "Intro [!! here][>> Run ˋr 1ˋ here]" in text, text
        assert "`" not in text and "ann@example.com" not in text
        assert len(commits) == 1
        message = commits[0]["message"]
        assert message.startswith("Accept comments on paper/a.qmd\n\n")
        assert (
            "Suggested-by: Ann Co-authored-by: X <x@y.z> (not signed in)"
            in (message)
        )
        assert f"Suggested-by: {guest.account.name}" in message
        assert client.get(base, headers=headers).json() == []
        db.expire_all()
        assert (
            db.exec(
                select(PendingComment).where(
                    PendingComment.project_id == project.id
                )
            ).all()
            == []
        )
