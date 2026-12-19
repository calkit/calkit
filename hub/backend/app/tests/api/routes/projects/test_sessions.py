"""Tests for ``app.api.routes.projects.sessions``."""

import base64
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api.routes.projects import sessions


class FakeGitHub:
    """Just enough of GitHub's API for sessions: repos with refs and files
    on them, forks, pull requests, and merges.
    """

    def __init__(self) -> None:
        self.refs: dict[str, dict[str, str]] = {"o/r": {"main": "m1"}}
        self.files: dict[tuple[str, str, str], str] = {}
        self.pulls: list[dict[str, Any]] = []
        self.commits: list[dict[str, Any]] = []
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
        if method == "GET" and rest == "":
            if repo not in self.refs:
                return self.status(404)
            info: dict[str, Any] = {"full_name": repo, "fork": repo != "o/r"}
            if repo != "o/r":
                info["parent"] = {"full_name": "o/r"}
            return self.ok(info)
        if method == "POST" and rest == "/forks":
            fork = f"{token.removesuffix('-token')}/r"
            self.refs.setdefault(fork, dict(self.refs["o/r"]))
            return self.status(202, {"full_name": fork})
        if method == "GET" and rest.startswith("/git/ref/heads/"):
            name = rest.removeprefix("/git/ref/heads/")
            if name not in self.refs.get(repo, {}):
                return self.status(404)
            return self.ok({"object": {"sha": self.refs[repo][name]}})
        if method == "POST" and rest == "/git/refs":
            name = body["ref"].removeprefix("refs/heads/")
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
            self.files[(repo, body["branch"], fpath)] = base64.b64decode(
                body["content"]
            ).decode()
            sha = f"c{len(self.commits) + 1}"
            self.commits.append(dict(body, repo=repo))
            self.refs[repo][body["branch"]] = sha
            return self.ok({"commit": {"sha": sha}})
        if method == "GET" and rest.startswith("/compare/"):
            return self.ok({"behind_by": self.main_ahead})
        if rest == "/pulls" and method == "GET":
            head = kwargs["params"]["head"]
            return self.ok([p for p in self.pulls if p["head"] == head])
        if rest == "/pulls" and method == "POST":
            pull = dict(body, number=7, html_url="https://pr/7")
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


def test_editing_session(
    client: TestClient, normal_user_token_headers: dict[str, str]
) -> None:
    fake = FakeGitHub()
    project = SimpleNamespace(
        id=uuid.uuid4(),
        github_repo="o/r",
        path="sub",
        current_user_access="read",
    )
    repo = MagicMock()
    repo.git.ls_remote.return_value = "m1\trefs/heads/main"
    target: dict[str, Any] = {"value": ("app-token", "o", False)}

    def get_target(*args: Any) -> Any:
        if isinstance(target["value"], HTTPException):
            raise target["value"]
        return target["value"]

    base = "/projects/o/r/editing-session"
    m = "app.api.routes.projects.sessions"
    with (
        patch(f"{m}.app.projects.get_project", return_value=project),
        patch(f"{m}.get_repo", return_value=repo),
        patch(f"{m}.get_default_branch", return_value="main"),
        patch(f"{m}._get_target", side_effect=get_target),
        patch(f"{m}._call_github", fake),
        patch(f"{m}.expire_shared_read_clone"),
        patch(f"{m}._fetch_from_fork") as fetch_from_fork,
        patch(f"{m}.time.sleep"),
    ):
        # Signed out, it builds on the default branch
        resp = client.get(base)
        assert resp.status_code == 200, resp.text
        assert resp.json()["head_sha"] == "m1"
        assert resp.json()["branch"] is None
        # With a grant, saving on what was loaded starts the session in the
        # project's repo, with a pull request, and the file in the project's
        # folder of the repo, credited to the editor
        resp = client.get(base, headers=normal_user_token_headers)
        state = resp.json()
        assert state["exists"] is False and state["problem"] is None
        branch = state["branch"]
        assert branch.startswith("calkit/session/")
        body = {"path": "paper/a.qmd", "text": "Hi\n", "base": "m1"}
        resp = client.post(
            f"{base}/files", json=body, headers=normal_user_token_headers
        )
        assert resp.status_code == 200, resp.text
        state = resp.json()
        assert state["exists"] and state["head_sha"] == "c1"
        assert state["fork"] is None
        assert (state["pr_number"], state["pr_url"]) == (7, "https://pr/7")
        assert fake.files[("o/r", branch, "sub/paper/a.qmd")] == "Hi\n"
        assert fake.commits[0]["message"] == "Edit paper/a.qmd"
        assert "author" in fake.commits[0]
        assert fake.pulls[0]["base"] == "main"
        assert fake.pulls[0]["head"] == f"o:{branch}"
        # Saving on a stale head is refused, so others' saves aren't
        # replaced, and a later save goes on the same session and pull
        # request
        resp = client.post(
            f"{base}/files", json=body, headers=normal_user_token_headers
        )
        assert resp.status_code == 409, resp.text
        resp = client.post(
            f"{base}/files",
            json=body | {"text": "Hey\n", "base": "c1", "message": "Tweak"},
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 200, resp.text
        assert fake.commits[1]["message"] == "Tweak"
        assert fake.commits[1]["sha"] == "blob"
        assert len(fake.pulls) == 1
        # Pulling the default branch in, once it's moved
        fake.main_ahead = 2
        resp = client.get(base, headers=normal_user_token_headers)
        assert resp.json()["behind"] == 2
        resp = client.post(f"{base}/pull", headers=normal_user_token_headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["head_sha"] == "merged"
        assert resp.json()["behind"] == 0
        fake.conflict = True
        resp = client.post(f"{base}/pull", headers=normal_user_token_headers)
        assert resp.status_code == 409
        assert "resolve on GitHub" in resp.json()["detail"]
        fake.conflict = False
        # Not into Git's folder or workflows, which CI would run
        for path in (".git/config", ".github/workflows/x.yml"):
            resp = client.post(
                f"{base}/files",
                json=body | {"path": path, "base": "merged"},
                headers=normal_user_token_headers,
            )
            assert resp.status_code == 400, resp.text
        # Without a grant, the session goes in a fork of the editor's, made
        # on its first save with their own token, and committed as them
        target["value"] = ("guest-token", "guest", True)
        fake.pulls.clear()
        resp = client.get(base, headers=normal_user_token_headers)
        assert resp.json()["exists"] is False
        assert resp.json()["fork"] is None
        assert resp.json()["head_sha"] == "m1"
        resp = client.post(
            f"{base}/files", json=body, headers=normal_user_token_headers
        )
        assert resp.status_code == 200, resp.text
        state = resp.json()
        assert state["fork"] == "guest/r" and state["exists"]
        assert fake.files[("guest/r", branch, "sub/paper/a.qmd")] == "Hi\n"
        assert "author" not in fake.commits[-1]
        assert fake.pulls[0]["head"] == f"guest:{branch}"
        assert {t for _, p, t in fake.calls if "guest/r" in p} == {
            "guest-token"
        }
        assert fetch_from_fork.call_args.args[1:] == (
            "guest/r",
            branch,
            state["head_sha"],
        )
        # Pulling in a fork catches its default branch up first
        fake.main_ahead = 1
        resp = client.post(f"{base}/pull", headers=normal_user_token_headers)
        assert resp.status_code == 200, resp.text
        assert ("POST", "/repos/guest/r/merge-upstream", "guest-token") in (
            fake.calls
        )
        # When saving isn't possible, the editor's told why
        target["value"] = HTTPException(409, "GitHub account needed to save")
        resp = client.get(base, headers=normal_user_token_headers)
        assert resp.json()["problem"] == "GitHub account needed to save"
        resp = client.post(
            f"{base}/files", json=body, headers=normal_user_token_headers
        )
        assert resp.status_code == 409
        # Writers save to the default branch instead
        project.current_user_access = "write"
        resp = client.get(base, headers=normal_user_token_headers)
        assert resp.status_code == 400


def test_get_target() -> None:
    project = SimpleNamespace(github_repo="o/r")
    user = SimpleNamespace(github_username=None)
    m = "app.api.routes.projects.sessions"
    session: Any = None
    # Granted, the App pushes to the project's repo
    with (
        patch(f"{m}.has_push_grant", return_value=True),
        patch(
            f"{m}.github.get_app_installation_token", return_value="app-token"
        ),
    ):
        assert sessions._get_target(session, project, user) == (  # type: ignore[arg-type]
            "app-token",
            "o",
            False,
        )
    with (
        patch(f"{m}.has_push_grant", return_value=True),
        patch(
            f"{m}.github.get_app_installation_token",
            side_effect=HTTPException(502, "Not installed"),
        ),
        pytest.raises(HTTPException, match="isn't installed on o/r"),
    ):
        sessions._get_target(session, project, user)  # type: ignore[arg-type]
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
