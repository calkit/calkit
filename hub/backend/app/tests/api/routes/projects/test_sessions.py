"""Tests for ``app.api.routes.projects.sessions``."""

import base64
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlmodel import Session

from app import users
from app.api.routes.projects import sessions
from app.config import settings
from app.core import utcnow
from app.models import Project, UserCreate, UserProjectAccess
from app.models.core import ROLE_IDS
from app.tests import authentication_token_from_email


class FakeGitHub:
    """Just enough of GitHub's API for sessions: repos with refs and files
    on them, forks, pull requests, and merges.
    """

    def __init__(self, upstream: str) -> None:
        self.upstream = upstream
        self.refs: dict[str, dict[str, str]] = {upstream: {"main": "m1"}}
        self.merged: set[int] = set()
        self.closed: set[int] = set()
        self.fail_put = False
        self.files: dict[tuple[str, str, str], str] = {}
        self.pulls: list[dict[str, Any]] = []
        self.commits: list[dict[str, Any]] = []
        # What each branch has that the default branch doesn't
        self.ahead: dict[tuple[str, str], list[str]] = {}
        self.calls: list[tuple[str, str, str]] = []
        self.main_ahead = 0
        self.conflict = False

    def __call__(
        self, method: str, path: str, token: str, **kwargs: Any
    ) -> SimpleNamespace:
        self.calls.append((method, path, token))
        parts = path.split("/")
        repo = "/".join(parts[2:4])
        rest = "/" + "/".join(parts[4:]) if len(parts) > 4 else ""
        body = kwargs.get("json") or {}
        if method == "POST" and rest == "/forks":
            fork = f"{token.removesuffix('-token')}/r"
            self.refs.setdefault(fork, dict(self.refs[self.upstream]))
            return self.status(202, {"full_name": fork})
        if method == "GET" and rest.startswith("/git/ref/heads/"):
            name = rest.removeprefix("/git/ref/heads/")
            if name not in self.refs.get(repo, {}):
                return self.status(404)
            return self.ok({"object": {"sha": self.refs[repo][name]}})
        if method == "POST" and rest == "/git/refs":
            name = body["ref"].removeprefix("refs/heads/")
            if name in self.refs[repo]:
                return self.status(422, "Reference already exists")
            self.refs[repo][name] = body["sha"]
            return self.status(201, {})
        if rest.startswith("/contents/"):
            fpath = rest.removeprefix("/contents/")
            if method == "GET":
                key = (repo, kwargs["params"]["ref"], fpath)
                return (
                    self.ok({"sha": "blob"})
                    if key in self.files
                    else (self.status(404))
                )
            if self.fail_put:
                return self.status(502, "Server error")
            self.files[(repo, body["branch"], fpath)] = base64.b64decode(
                body["content"]
            ).decode()
            sha = f"c{len(self.commits) + 1}"
            self.commits.append(dict(body, repo=repo))
            self.refs[repo][body["branch"]] = sha
            self.ahead.setdefault((repo, body["branch"]), []).append(sha)
            return self.ok({"commit": {"sha": sha}})
        if method == "GET" and rest.startswith("/compare/"):
            owner, branch = rest.split("...", 1)[1].split(":", 1)
            shas = next(
                (
                    v
                    for (r, b), v in self.ahead.items()
                    if b == branch and r.split("/")[0] == owner
                ),
                [],
            )
            return self.ok(
                {
                    "behind_by": self.main_ahead,
                    "total_commits": len(shas),
                    "commits": [{"sha": s} for s in shas],
                }
            )
        if rest == "/pulls" and method == "GET":
            head = kwargs["params"]["head"]
            return self.ok([p for p in self.pulls if p["head"] == head])
        if method == "GET" and rest.startswith("/pulls/"):
            number = int(rest.removeprefix("/pulls/"))
            merged = number in self.merged
            closed = merged or number in self.closed
            return self.ok(
                {"merged": merged, "state": "closed" if closed else "open"}
            )
        if rest == "/pulls" and method == "POST":
            pull = dict(body, number=7 + len(self.pulls))
            self.pulls.append(pull)
            return self.status(201, pull)
        if rest == "/merge-upstream":
            return self.ok({})
        if rest == "/merges":
            if self.conflict:
                return self.status(409)
            if not self.main_ahead:
                return self.status(204)
            self.main_ahead = 0
            self.refs[repo][body["base"]] = "merged"
            self.ahead[(repo, body["base"])].append("merged")
            return self.status(201, {"sha": "merged"})
        raise AssertionError(f"Unexpected {method} {path}")

    def ok(self, data: Any) -> SimpleNamespace:
        return self.status(200, data)

    def status(self, code: int, data: Any = None) -> SimpleNamespace:
        return SimpleNamespace(
            ok=200 <= code < 300,
            status_code=code,
            json=lambda: data,
            text=str(data),
        )


def test_project_sessions(
    client: TestClient, db: Session, normal_user_token_headers: dict[str, str]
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
        title="Sessions",
        git_repo_url=f"https://github.com/o/r{suffix}",
        owner_account_id=owner.account.id,
        is_public=True,
        path="sub",
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    # Granted session access, as by a session invite
    guest = users.get_user_by_email(session=db, email=settings.EMAIL_TEST_USER)
    assert guest is not None
    # Credited by email only once it's verified
    guest.email_verified_at = utcnow()
    db.add(guest)
    db.add(
        UserProjectAccess(
            user_id=guest.id,
            project_id=project.id,
            role_id=ROLE_IDS["read"],
            can_push_sessions=True,
        )
    )
    db.commit()
    upstream = f"o/r{suffix}"
    fake = FakeGitHub(upstream)
    repo = MagicMock()
    repo.git.ls_remote.return_value = "m1\trefs/heads/main"
    project.current_user_access = "read"
    in_fork = {"value": False}

    def get_target(*args: Any) -> tuple[str, str, bool]:
        if in_fork["value"]:
            return "guest-token", "guest", True
        return "app-token", "o", False

    def get_token(name: str) -> Any:
        return lambda *args, **kwargs: f"{name}-token"

    base = f"/projects/{owner.account.name}/{project.name}/sessions"
    m = "app.api.routes.projects.sessions"
    with (
        patch(f"{m}.app.projects.get_project", return_value=project),
        patch(f"{m}.get_repo", return_value=repo),
        patch(f"{m}.get_default_branch", return_value="main"),
        patch(f"{m}._get_target", side_effect=get_target),
        patch(f"{m}._get_app_token", side_effect=get_token("app")),
        patch(f"{m}._get_user_token", side_effect=get_token("guest")),
        patch(f"{m}._github_token_for_repo", side_effect=get_token("app")),
        patch(f"{m}._call_github", fake),
        patch(f"{m}.expire_shared_read_clone"),
        patch(f"{m}._fetch_from_fork") as fetch_from_fork,
        patch(f"{m}.time.sleep"),
        patch(
            "app.api.routes.projects.core.app.projects."
            "revoke_google_file_grants",
            return_value=[],
        ),
    ):
        headers = normal_user_token_headers
        other = authentication_token_from_email(
            client=client, email=owner.email, db=db
        )
        assert client.get(base).status_code == 401
        # Starting one numbers it, and makes no branch until it's saved to,
        # so it builds on the default branch
        resp = client.post(base, json={"doc_path": "a.qmd"}, headers=headers)
        assert resp.status_code == 200, resp.text
        sid = resp.json()["id"]
        branch = resp.json()["branch"]
        assert resp.json()["number"] == 1
        assert branch == f"calkit/session/1-{sid.replace('-', '')[:7]}"
        assert resp.json()["direct"] is False
        assert resp.json()["machine_id"] is None
        resp = client.get(f"{base}/{sid}", headers=headers)
        state = resp.json()
        assert state["exists"] is False and state["head_sha"] == "m1"
        assert state["status"] == "open" and state["problem"] is None
        # With a grant, saving on what was loaded makes its branch in the
        # project's repo, with the file in the project's folder, credited to
        # the editor, and no pull request yet
        body = {"path": "paper/a.qmd", "text": "Hi\n", "base": "m1"}
        resp = client.post(f"{base}/{sid}/files", json=body, headers=headers)
        assert resp.status_code == 200, resp.text
        state = resp.json()
        assert state["exists"] and state["head_sha"] == "c1"
        assert state["fork"] is None and state["pr_number"] is None
        assert fake.files[(upstream, branch, "sub/paper/a.qmd")] == "Hi\n"
        assert fake.commits[0]["message"] == "Edit paper/a.qmd"
        assert fake.commits[0]["author"]["email"] == guest.email
        assert not fake.pulls
        # Saving on a stale head is refused, so others' saves aren't
        # replaced, and a later save goes on the same branch
        resp = client.post(f"{base}/{sid}/files", json=body, headers=headers)
        assert resp.status_code == 409, resp.text
        resp = client.post(
            f"{base}/{sid}/files",
            json=body | {"text": "Hey\n", "base": "c1", "message": "Tweak"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        assert fake.commits[1]["message"] == "Tweak"
        assert fake.commits[1]["sha"] == "blob"
        assert resp.json()["n_commits"] == 2
        # Not into Git's folder or workflows, which CI would run
        for path in (".git/config", ".github/workflows/x.yml"):
            resp = client.post(
                f"{base}/{sid}/files",
                json=body | {"path": path, "base": "c2"},
                headers=headers,
            )
            assert resp.status_code == 400, resp.text
        # Names are escaped, so they can't turn into another path there
        resp = client.post(
            f"{base}/{sid}/files",
            json=body | {"path": "%2egithub/C# x.yml", "base": "c2"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        assert (upstream, branch, "sub/%252egithub/C%23%20x.yml") in fake.files
        fake.ahead[(upstream, branch)].pop()
        fake.refs[upstream][branch] = "c2"
        # Pulling the default branch in, once it's moved
        fake.main_ahead = 2
        resp = client.get(f"{base}/{sid}", headers=headers)
        assert resp.json()["behind"] == 2
        resp = client.post(f"{base}/{sid}/pull", headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["head_sha"] == "merged"
        assert resp.json()["behind"] == 0
        assert resp.json()["n_commits"] == 3
        # Commits made outside the hub count too, e.g., a maintainer's push
        fake.ahead[(upstream, branch)].append("theirs")
        resp = client.get(f"{base}/{sid}", headers=headers)
        assert resp.json()["n_commits"] == 4
        fake.conflict = True
        resp = client.post(f"{base}/{sid}/pull", headers=headers)
        assert resp.status_code == 409
        assert "resolve on GitHub" in resp.json()["detail"]
        fake.conflict = False
        # Submitting opens the pull request, with a note to the owners
        resp = client.post(
            f"{base}/{sid}/submit",
            json={"title": "Fix typos", "body": "Please check"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        state = resp.json()
        assert state["status"] == "submitted" and state["pr_number"] == 7
        assert state["pr_url"] == f"https://github.com/{upstream}/pull/7"
        assert fake.pulls[0]["head"] == f"o:{branch}"
        assert fake.pulls[0]["title"] == "Fix typos"
        assert fake.pulls[0]["body"].endswith("Please check")
        # Removing them as a collaborator stops their sessions in the
        # project's repo, and an invite later doesn't bring it back
        resp = client.delete(
            f"/projects/{owner.account.name}/{project.name}/collaborators/"
            f"by-user/{guest.id}",
            headers=other,
        )
        assert resp.status_code == 200, resp.text
        resp = client.get(f"{base}/{sid}", headers=headers)
        assert resp.json()["problem"] == "Session access revoked"
        resp = client.post(
            f"{base}/{sid}/files",
            json=body | {"base": resp.json()["head_sha"]},
            headers=headers,
        )
        assert resp.status_code == 409, resp.text
        assert client.post(
            f"{base}/{sid}/pull", headers=headers
        ).status_code == (400)
        db.expire_all()
        access = db.get(UserProjectAccess, (guest.id, project.id))
        assert access is not None and not access.can_push_sessions
        access.role_id = ROLE_IDS["read"]
        access.can_push_sessions = True
        db.add(access)
        db.commit()
        # Without a grant, a session goes in a fork of the editor's, made on
        # its first save with their own token, and committed as them
        in_fork["value"] = True
        resp = client.post(base, json={"doc_path": "a.qmd"}, headers=headers)
        sid2 = resp.json()["id"]
        branch2 = resp.json()["branch"]
        assert resp.json()["number"] == 2
        resp = client.post(f"{base}/{sid2}/files", json=body, headers=headers)
        assert resp.status_code == 200, resp.text
        state = resp.json()
        assert state["fork"] == "guest/r" and state["exists"]
        assert fake.files[("guest/r", branch2, "sub/paper/a.qmd")] == "Hi\n"
        assert "author" not in fake.commits[-1]
        assert {t for _, p, t in fake.calls if "guest/r" in p} == {
            "guest-token"
        }
        assert fetch_from_fork.call_args.args[1:] == (
            "guest/r",
            branch2,
            state["head_sha"],
        )
        # Pulling in a fork catches its default branch up first
        fake.main_ahead = 1
        resp = client.post(f"{base}/{sid2}/pull", headers=headers)
        assert resp.status_code == 200, resp.text
        assert ("POST", "/repos/guest/r/merge-upstream", "guest-token") in (
            fake.calls
        )
        resp = client.post(
            f"{base}/{sid2}/submit", json={"title": "More"}, headers=headers
        )
        assert resp.status_code == 200, resp.text
        assert fake.pulls[-1]["head"] == f"guest:{branch2}"
        # Listed, latest first, catching up with pull requests merged on
        # GitHub, until archived, and only writers see everyone's
        resp = client.post(base, json={"doc_path": "b.qmd"}, headers=headers)
        sid3 = resp.json()["id"]
        # A first save that fails after making its branch can be tried again
        fake.fail_put = True
        resp = client.post(f"{base}/{sid3}/files", json=body, headers=headers)
        assert resp.status_code == 502, resp.text
        fake.fail_put = False
        resp = client.post(f"{base}/{sid3}/files", json=body, headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["exists"] and resp.json()["n_commits"] == 1
        resp = client.get(base, headers=headers)
        assert [s["id"] for s in resp.json()] == [sid3, sid2, sid]
        fake.merged.add(7)
        resp = client.get(base, headers=headers)
        assert [s["status"] for s in resp.json()] == [
            "open",
            "submitted",
            "merged",
        ]
        resp = client.get(f"{base}/{sid}", headers=headers)
        assert resp.json()["status"] == "merged"
        assert resp.json()["problem"] == "Session merged"
        # Closed on GitHub, then reopened
        fake.closed.add(8)
        resp = client.get(f"{base}/{sid2}", headers=headers)
        assert resp.json()["status"] == "closed"
        fake.closed.clear()
        resp = client.get(f"{base}/{sid2}", headers=headers)
        assert resp.json()["status"] == "submitted"
        assert client.get(
            f"{base}?everyone=true", headers=headers
        ).status_code == (403)
        # Archiving one whose work is done, which keeps it in the history,
        # renaming, and bringing one back
        resp = client.patch(
            f"{base}/{sid}",
            json={"archived": True, "title": "Typos"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["archived"] and resp.json()["title"] == "Typos"
        resp = client.get(base, headers=headers)
        assert [s["id"] for s in resp.json()] == [sid3, sid2]
        resp = client.get(f"{base}?archived=true", headers=headers)
        assert [s["id"] for s in resp.json()] == [sid]
        resp = client.patch(
            f"{base}/{sid2}", json={"archived": True}, headers=headers
        )
        resp = client.patch(
            f"{base}/{sid2}", json={"archived": False}, headers=headers
        )
        assert resp.json()["archived"] is None
        # Closing one that wasn't submitted archives it
        resp = client.delete(f"{base}/{sid3}", headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "closed" and resp.json()["archived"]
        resp = client.get(base, headers=headers)
        assert [s["id"] for s in resp.json()] == [sid2]
        resp = client.get(f"{base}?archived=true", headers=headers)
        assert [s["id"] for s in resp.json()] == [sid3, sid]
        resp = client.delete(f"{base}/{sid}", headers=headers)
        assert resp.status_code == 400
        # Someone else's isn't found
        assert client.get(f"{base}/{sid2}", headers=other).status_code == 404
        resp = client.patch(
            f"{base}/{sid2}", json={"archived": True}, headers=other
        )
        assert resp.status_code == 404
    guest.email_verified_at = None
    db.add(guest)
    db.commit()


def test_get_target() -> None:
    project = SimpleNamespace(github_repo="o/r", current_user_access="read")
    user = SimpleNamespace(github_username=None)
    m = "app.api.routes.projects.sessions"
    session: Any = None
    # Granted, the App pushes to the project's repo
    # Granted, the App pushes to the project's repo, with a token that can
    # do only what sessions need
    with (
        patch(f"{m}.has_push_grant", return_value=True),
        patch(
            f"{m}.github.get_app_installation_token", return_value="app-token"
        ) as get_app_installation_token,
    ):
        assert sessions._get_target(session, project, user) == (  # type: ignore[arg-type]
            "app-token",
            "o",
            False,
        )
    assert get_app_installation_token.call_args.kwargs["permissions"] == {
        "contents": "write",
        "pull_requests": "write",
    }
    for detail, match in [
        ("GitHub returned 404 (Not Found)", "isn't installed on o/r"),
        ("GitHub returned 422 (Bad permissions)", "can't write pull requests"),
    ]:
        with (
            patch(f"{m}.has_push_grant", return_value=True),
            patch(
                f"{m}.github.get_app_installation_token",
                side_effect=HTTPException(502, detail),
            ),
            pytest.raises(HTTPException, match=match),
        ):
            sessions._get_target(session, project, user)  # type: ignore[arg-type]
    # Without the grant any more, the App doesn't push for them
    with (
        patch(f"{m}.has_push_grant", return_value=False),
        pytest.raises(HTTPException, match="Session access revoked"),
    ):
        sessions._get_upstream_token(session, project, user)  # type: ignore[arg-type]
    # A writer pushes there with their own token, as for their other writes
    project.current_user_access = "write"
    with (
        patch(f"{m}.has_push_grant", return_value=True),
        patch(f"{m}._github_token_for_repo", return_value="user-token"),
    ):
        assert sessions._get_target(session, project, user) == (  # type: ignore[arg-type]
            "user-token",
            "o",
            False,
        )
    with (
        patch(f"{m}.has_push_grant", return_value=True),
        patch(f"{m}._github_token_for_repo", return_value=None),
        pytest.raises(HTTPException, match="Reconnect GitHub"),
    ):
        sessions._get_target(session, project, user)  # type: ignore[arg-type]
    project.current_user_access = "read"
    # Otherwise it's the editor's own fork, which needs GitHub
    with patch(f"{m}.has_push_grant", return_value=False):
        with pytest.raises(HTTPException, match="GitHub account needed"):
            sessions._get_target(session, project, user)  # type: ignore[arg-type]
        user.github_username = "guest"
        with patch(f"{m}.users.get_github_token", return_value="guest-token"):
            assert sessions._get_target(session, project, user) == (  # type: ignore[arg-type]
                "guest-token",
                "guest",
                True,
            )
        with (
            patch(
                f"{m}.users.get_github_token",
                side_effect=HTTPException(404, "No github credential found"),
            ),
            pytest.raises(HTTPException, match="Reconnect GitHub"),
        ):
            sessions._get_target(session, project, user)  # type: ignore[arg-type]
