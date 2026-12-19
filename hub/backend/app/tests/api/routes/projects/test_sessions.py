"""Tests for ``app.api.routes.projects.sessions``."""

import base64
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from fastapi import HTTPException
from fastapi.testclient import TestClient


class FakeGitHub:
    """Just enough of GitHub's API for a session: refs, files on them,
    pull requests, and merges.
    """

    def __init__(self) -> None:
        self.refs = {"main": "m1"}
        self.files: dict[tuple[str, str], str] = {}
        self.pulls: list[dict[str, Any]] = []
        self.commits: list[dict[str, Any]] = []
        self.main_ahead = 0
        self.conflict = False

    def __call__(
        self, method: str, path: str, token: str, **kwargs: Any
    ) -> SimpleNamespace:
        assert token == "app-token"
        repo = "/repos/o/r"
        rest = path.removeprefix(repo)
        if method == "GET" and rest == "":
            return self.ok({"default_branch": "main"})
        if method == "GET" and rest.startswith("/git/ref/heads/"):
            name = rest.removeprefix("/git/ref/heads/")
            if name not in self.refs:
                return self.status(404)
            return self.ok({"object": {"sha": self.refs[name]}})
        if method == "POST" and rest == "/git/refs":
            name = kwargs["json"]["ref"].removeprefix("refs/heads/")
            self.refs[name] = kwargs["json"]["sha"]
            return self.status(201, {})
        if rest.startswith("/contents/"):
            fpath = rest.removeprefix("/contents/")
            if method == "GET":
                branch = kwargs["params"]["ref"]
                if (branch, fpath) not in self.files:
                    return self.status(404)
                return self.ok({"sha": "blob"})
            body = kwargs["json"]
            self.files[(body["branch"], fpath)] = base64.b64decode(
                body["content"]
            ).decode()
            sha = f"c{len(self.commits) + 1}"
            self.commits.append(body)
            self.refs[body["branch"]] = sha
            return self.ok({"commit": {"sha": sha}})
        if method == "GET" and rest.startswith("/compare/"):
            return self.ok({"ahead_by": self.main_ahead})
        if rest == "/pulls" and method == "GET":
            head = kwargs["params"]["head"].split(":", 1)[1]
            return self.ok([p for p in self.pulls if p["head"] == head])
        if rest == "/pulls" and method == "POST":
            pull = dict(kwargs["json"], number=7, html_url="https://pr/7")
            self.pulls.append(pull)
            return self.status(201, pull)
        if rest == "/merges":
            if self.conflict:
                return self.status(409)
            if not self.main_ahead:
                return self.status(204)
            self.main_ahead = 0
            self.refs[kwargs["json"]["base"]] = "merged"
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
    base = "/projects/o/r/editing-session"
    with (
        patch(
            "app.api.routes.projects.sessions.app.projects.get_project",
            return_value=project,
        ),
        patch(
            "app.api.routes.projects.sessions.github"
            ".get_app_installation_token",
            return_value="app-token",
        ),
        patch("app.api.routes.projects.sessions._call_github", fake),
        patch("app.api.routes.projects.sessions.expire_shared_read_clone"),
    ):
        # Signed out, it builds on the default branch
        resp = client.get(base)
        assert resp.status_code == 200, resp.text
        assert resp.json()["head_sha"] == "m1"
        assert resp.json()["branch"] is None
        # Signed in, nothing's saved yet
        resp = client.get(base, headers=normal_user_token_headers)
        state = resp.json()
        assert state["exists"] is False and state["problem"] is None
        branch = state["branch"]
        assert branch.startswith("calkit/session/")
        # Saving on what was loaded starts the session, with a pull request,
        # and the file in the project's folder of the repo
        body = {"path": "paper/a.qmd", "text": "Hi\n", "base": "m1"}
        resp = client.post(
            f"{base}/files", json=body, headers=normal_user_token_headers
        )
        assert resp.status_code == 200, resp.text
        state = resp.json()
        assert state["exists"] and state["head_sha"] == "c1"
        assert (state["pr_number"], state["pr_url"]) == (7, "https://pr/7")
        assert fake.files[(branch, "sub/paper/a.qmd")] == "Hi\n"
        assert fake.commits[0]["message"] == "Edit paper/a.qmd"
        assert fake.pulls[0]["base"] == "main"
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
        # Not into Git's folder, and not for writers, who save to the
        # default branch
        resp = client.post(
            f"{base}/files",
            json=body | {"path": ".git/config", "base": "merged"},
            headers=normal_user_token_headers,
        )
        assert resp.status_code == 400
        project.current_user_access = "write"
        resp = client.get(base, headers=normal_user_token_headers)
        assert resp.status_code == 400
        project.current_user_access = "read"
    # Without the App on the repo, the editor is told why it can't save
    with (
        patch(
            "app.api.routes.projects.sessions.app.projects.get_project",
            return_value=project,
        ),
        patch(
            "app.api.routes.projects.sessions.github"
            ".get_app_installation_token",
            side_effect=HTTPException(502, "Not installed"),
        ),
    ):
        resp = client.get(base, headers=normal_user_token_headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["problem"] == (
            "Calkit's GitHub App isn't installed on o/r"
        )
