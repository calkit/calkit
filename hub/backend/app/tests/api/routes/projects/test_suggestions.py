"""Tests for ``app.api.routes.projects.suggestions``."""

import base64
import re
import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app import users
from app.api.routes.projects import suggestions
from app.api.routes.projects.access import Access
from app.core import utcnow
from app.models import (
    Notification,
    Project,
    ProjectPartAccess,
    Todo,
    UserCreate,
)
from app.tests import authentication_token_from_email, create_random_user


class FakeGitHub:
    """Just enough of GitHub's API for suggestions: repos with refs and
    files on them, forks, pull requests, and merges.
    """

    def __init__(self, upstream: str) -> None:
        self.upstream = upstream
        self.refs: dict[str, dict[str, str]] = {upstream: {"main": "m1"}}
        self.merged: set[int] = set()
        # The head each merge was held to, if any
        self.merge_shas: list[str | None] = []
        self.closed: set[int] = set()
        # Pull requests that can't merge, and whether GitHub says yet
        self.unmergeable: set[int] = set()
        self.mergeable_known = True
        self.fail_put = False
        self.files: dict[tuple[str, str, str], str] = {}
        self.pulls: list[dict[str, Any]] = []
        # Open pull requests made on GitHub, as it lists them
        self.external: list[dict[str, Any]] = []
        self.commits: list[dict[str, Any]] = []
        # What each branch has that the default branch doesn't
        self.ahead: dict[tuple[str, str], list[str]] = {}
        self.calls: list[tuple[str, str, str]] = []
        self.main_ahead = 0
        self.conflict = False
        # Accounts the App is on, and whether only on some of their repos
        self.installed: dict[str, str] = {}

    def __call__(
        self, method: str, path: str, token: str, **kwargs: Any
    ) -> SimpleNamespace:
        self.calls.append((method, path, token))
        parts = path.split("/")
        repo = "/".join(parts[2:4])
        rest = "/" + "/".join(parts[4:]) if len(parts) > 4 else ""
        body = kwargs.get("json") or {}
        if method == "GET" and path.endswith("/installation"):
            selection = self.installed.get(parts[2])
            if selection is None:
                return self.status(404)
            return self.ok({"repository_selection": selection})
        if method == "POST" and rest == "/forks":
            fork = f"{token.removesuffix('-token')}/r"
            if fork.split("/")[0] not in self.installed:
                return self.status(403, "Resource not accessible")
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
                    self.ok(
                        {
                            "sha": "blob",
                            "encoding": "base64",
                            "content": base64.b64encode(
                                self.files[key].encode()
                            ).decode(),
                        }
                    )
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
            head = kwargs["params"].get("head")
            if head is None:
                return self.ok(self.external)
            return self.ok([p for p in self.pulls if p["head"] == head])
        if method == "GET" and rest == "":
            return self.ok({"default_branch": "main"})
        if method == "GET" and rest.endswith("/files"):
            return self.ok(
                [
                    {
                        "filename": "paper.qmd",
                        "status": "modified",
                        "additions": 1,
                        "deletions": 1,
                        "patch": "@@ -1 +1 @@\n-teh\n+the",
                        "sha": "f1",
                    }
                ]
            )
        if method == "PUT" and rest.endswith("/merge"):
            # Merge commits aren't allowed, as on a repo set to squash
            if "merge_method" not in body:
                return self.status(405, {"message": "Not allowed"})
            self.merge_shas.append(body.get("sha"))
            self.merged.add(int(parts[5]))
            return self.ok({"merged": True})
        if method == "PATCH" and rest.startswith("/pulls/"):
            self.closed.add(int(parts[5]))
            return self.ok({})
        if method == "GET" and rest.startswith("/pulls/"):
            number = int(rest.removeprefix("/pulls/"))
            merged = number in self.merged
            closed = merged or number in self.closed
            return self.ok(
                {
                    "merged": merged,
                    "state": "closed" if closed else "open",
                    "mergeable": number not in self.unmergeable
                    if self.mergeable_known
                    else None,
                    "head": {"sha": "h1"},
                }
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


@patch("app.mixpanel.track")
def test_suggestions(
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
        title="Suggestions",
        git_repo_url=f"https://github.com/o/r{suffix}",
        owner_account_id=owner.account.id,
        is_public=True,
        path="sub",
        # Closed to the public at first, to show what a request grants
        public_collab="off",
    )
    db.add(project)
    # Someone who can read it, with a verified email, so commits are theirs
    guest = create_random_user(db)
    gh = f"gh{suffix}"
    guest.account.github_name = gh
    db.add(guest.account)
    guest.email_verified_at = utcnow()
    db.add(guest)
    db.commit()
    db.refresh(project)
    upstream = f"o/r{suffix}"
    fake = FakeGitHub(upstream)
    fake.installed[gh] = "all"
    repo = MagicMock()
    repo.git.ls_remote.return_value = "m1\trefs/heads/main"
    # The commits its folder was looked up at
    looked_up: list[str] = []

    def get_path_at_ref(project: Project, repo: Any, ref: str) -> str:
        looked_up.append(ref)
        return str(project.path)

    todos = f"/projects/{owner.account.name}/{project.name}/todos"
    base = f"{todos}/suggestions"
    m = "app.api.routes.projects.suggestions"
    settings = MagicMock(
        frontend_host="https://hub.test", emails_enabled=False
    )
    with (
        patch("app.projects._resolve_github_collaborator_access"),
        patch("app.api.routes.projects.access.settings", settings),
        patch("app.api.routes.projects.todos.settings", settings),
        patch(f"{m}.get_repo", return_value=repo),
        patch(f"{m}.get_default_branch", return_value="main"),
        patch(f"{m}.get_path_at_ref", get_path_at_ref),
        patch("app.github.get_app_write_token", return_value="app-token"),
        patch("app.github.create_app_token", return_value="app-jwt"),
        patch(f"{m}.users.get_github_token", return_value=f"{gh}-token"),
        patch(f"{m}._github_token_for_repo", return_value="owner-token"),
        patch("app.github.call_api", fake),
        patch(f"{m}.expire_shared_read_clone"),
        patch(f"{m}.fetch_from_fork") as fetch_from_fork,
        patch(f"{m}.time.sleep"),
        patch(f"{m}.STATUS_TTL_SECONDS", 0),
    ):
        headers = authentication_token_from_email(
            client=client, email=guest.email, db=db
        )
        other = authentication_token_from_email(
            client=client, email=owner.email, db=db
        )
        # Without access, nothing
        resp = client.post(
            base, json={"doc_path": "paper/a.qmd"}, headers=headers
        )
        assert resp.status_code == 409
        # Asked to suggest changes to a document, which grants that
        resp = client.post(
            todos,
            json={
                "title": "Fix intro",
                "target_kind": "document",
                "target_path": "paper/a.qmd",
                "assignee_account_name": guest.account.name,
                "grant": "suggest",
            },
            headers=other,
        )
        assert resp.status_code == 200, resp.text
        ask = resp.json()
        # Starting one numbers it, and makes no branch until it's saved to,
        # so it builds on the default branch
        resp = client.post(
            base,
            json={"doc_path": "paper/a.qmd", "parent_number": ask["number"]},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        created = resp.json()
        number = created["number"]
        branch = created["branch"]
        assert number == ask["number"] + 1 and created["secret"] is None
        assert branch == (
            f"calkit/changes/{number}-{created['id'].replace('-', '')[:7]}"
        )
        assert created["parent_number"] == ask["number"]
        assert created["suggestion_state"] == "draft"
        assert created["assignee_account_name"] == owner.account.name
        url = f"{todos}/{number}"
        resp = client.get(f"{url}/suggestion", headers=headers)
        state = resp.json()
        assert state["exists"] is False and state["head_sha"] == "m1"
        assert state["problem"] is None
        # Drafts are only whoever made them, and writers', to see, and on
        # no one's list to review
        assert client.get(url).status_code == 404
        resp = client.get("/user/todos", headers=other)
        assert number not in [t["number"] for t in resp.json()]
        # Saving on what was loaded makes its branch in the project's repo,
        # by the App, with the file in the project's folder, credited to the
        # editor, and no pull request yet
        body = {"path": "paper/a.qmd", "text": "Hi\n", "base": "m1"}
        resp = client.post(f"{url}/files", json=body, headers=headers)
        assert resp.status_code == 200, resp.text
        state = resp.json()
        assert state["exists"] and state["head_sha"] == "c1"
        assert state["fork"] is None and state["pr_number"] is None
        assert fake.files[(upstream, branch, "sub/paper/a.qmd")] == "Hi\n"
        assert looked_up == ["m1"]
        assert fake.commits[0]["message"] == "Edit paper/a.qmd"
        # Credited by their GitHub no-reply address, not the email they
        # signed in with, which may be private there
        assert (
            fake.commits[0]["author"]["email"]
            == f"{gh}@users.noreply.github.com"
        )
        assert {t for _, p, t in fake.calls if upstream in p} == {"app-token"}
        assert not fake.pulls
        # Saving on a stale head is refused, so others' saves aren't
        # replaced, and a later save goes on the same branch
        resp = client.post(f"{url}/files", json=body, headers=headers)
        assert resp.status_code == 409, resp.text
        resp = client.post(
            f"{url}/files",
            json=body
            | {
                "text": "Hey\n",
                "base": "c1",
                # On one line, so it can't credit anyone in a trailer
                "message": "Tweak\n\nCo-authored-by: X <x@example.com>",
            },
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        assert fake.commits[1]["message"] == (
            "Tweak Co-authored-by: X <x@example.com>"
        )
        assert fake.commits[1]["sha"] == "blob"
        assert resp.json()["n_commits"] == 2
        # Not into Git's folder or workflows, which CI would run
        for path in (".git/config", ".github/workflows/x.yml"):
            resp = client.post(
                f"{url}/files",
                json=body | {"path": path, "base": "c2"},
                headers=headers,
            )
            assert resp.status_code == 400, resp.text
        # Names are escaped, so they can't turn into another path there
        resp = client.post(
            f"{url}/files",
            json=body | {"path": "paper/%2egithub/C# x.yml", "base": "c2"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        assert (
            upstream,
            branch,
            "sub/paper/%252egithub/C%23%20x.yml",
        ) in fake.files
        fake.ahead[(upstream, branch)].pop()
        fake.refs[upstream][branch] = "c2"
        # Only as far as the grant covers, e.g., a document's folder
        resp = client.post(
            f"{url}/files",
            json=body | {"path": "data/x.csv", "base": "c2"},
            headers=headers,
        )
        assert resp.status_code == 409
        # Pulling the default branch in, once it's moved
        fake.main_ahead = 2
        resp = client.get(f"{url}/suggestion", headers=headers)
        assert resp.json()["behind"] == 2
        resp = client.post(f"{url}/pull", headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["head_sha"] == "merged"
        assert resp.json()["behind"] == 0
        assert resp.json()["n_commits"] == 3
        # Commits made outside the hub count too, e.g., a maintainer's push
        fake.ahead[(upstream, branch)].append("theirs")
        resp = client.get(f"{url}/suggestion", headers=headers)
        assert resp.json()["n_commits"] == 4
        fake.conflict = True
        resp = client.post(f"{url}/pull", headers=headers)
        assert resp.status_code == 409
        assert "resolve on GitHub" in resp.json()["detail"]
        fake.conflict = False
        # Submitting opens the pull request, with a note, and answers the
        # ask, which was theirs, putting it on the owner's list
        resp = client.post(
            f"{url}/submission",
            json={"title": "Fix typos", "body": "Please check"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        state = resp.json()
        assert state["suggestion_state"] == "submitted"
        assert state["pr_number"] == 7
        assert state["pr_url"] == f"https://github.com/{upstream}/pull/7"
        assert fake.pulls[0]["head"] == f"o:{branch}"
        assert fake.pulls[0]["title"] == "Fix typos"
        assert fake.pulls[0]["body"].endswith("Please check")
        # Which links back to where it's reviewed on the hub, as does what
        # tells the owner there's one to review
        link = f"/{owner.account.name}/{project.name}/todo?todo={number}"
        assert "[on Calkit](" in fake.pulls[0]["body"]
        assert f"{link})." in fake.pulls[0]["body"]
        told = db.exec(
            select(Notification).where(Notification.user_id == owner.id)
        ).all()
        assert [(n.message.split(": ")[1], n.link) for n in told] == [
            ("Fix typos", link)
        ]
        resp = client.get(f"{todos}/{ask['number']}", headers=other)
        assert resp.json()["status"] == "done"
        assert resp.json()["n_children"] == 1
        resp = client.get(f"{todos}/{ask['number']}/replies", headers=other)
        assert resp.json()[0]["body"] == f"Submitted suggestion #{number}"
        resp = client.get("/user/todos", headers=other)
        assert number in [t["number"] for t in resp.json()]
        # Its to-do follows its pull request, not anyone's say
        resp = client.patch(url, json={"status": "done"}, headers=other)
        assert resp.status_code == 409
        # Taking back the grant stops it saving to the project's repo
        grant = db.exec(
            select(ProjectPartAccess).where(
                ProjectPartAccess.user_id == guest.id
            )
        ).one()
        db.delete(grant)
        db.commit()
        resp = client.get(f"{url}/suggestion", headers=headers)
        assert resp.json()["problem"] == "Can't suggest here"
        resp = client.post(
            f"{url}/files",
            json=body | {"base": resp.json()["head_sha"]},
            headers=headers,
        )
        assert resp.status_code == 409, resp.text
        # Unasked, the public suggest in their fork, if the project's open
        # to it, as one is unless its owner closed it, made on its first save with their own token, and committed
        # as them, for the writers to review
        resp = client.post(base, json={"doc_path": "a.qmd"}, headers=headers)
        assert resp.status_code == 409
        project.public_collab = "suggest"
        db.add(project)
        db.commit()
        resp = client.post(base, json={"doc_path": "a.qmd"}, headers=headers)
        assert resp.status_code == 200, resp.text
        number2 = resp.json()["number"]
        branch2 = resp.json()["branch"]
        assert resp.json()["assignee"] is None
        url2 = f"{todos}/{number2}"
        # Their token reaches only what Calkit's App does, so it has to be
        # on their account, which a failed save says
        del fake.installed[gh]
        resp = client.post(f"{url2}/files", json=body, headers=headers)
        assert resp.status_code == 409, resp.text
        assert resp.json()["detail"] == (
            f"Calkit app needed on GitHub account {gh}"
        )
        fake.installed[gh] = "all"
        resp = client.post(f"{url2}/files", json=body, headers=headers)
        assert resp.status_code == 200, resp.text
        state = resp.json()
        assert state["fork"] == f"{gh}/r" and state["exists"]
        assert fake.files[(f"{gh}/r", branch2, "sub/paper/a.qmd")] == "Hi\n"
        assert "author" not in fake.commits[-1]
        assert {t for _, p, t in fake.calls if f"{gh}/r" in p} == {
            f"{gh}-token"
        }
        assert fetch_from_fork.call_args.args[1:] == (
            f"{gh}/r",
            branch2,
            state["head_sha"],
        )
        # Pulling in a fork catches its default branch up first
        fake.main_ahead = 1
        resp = client.post(f"{url2}/pull", headers=headers)
        assert resp.status_code == 200, resp.text
        assert ("POST", f"/repos/{gh}/r/merge-upstream", f"{gh}-token") in (
            fake.calls
        )
        resp = client.post(
            f"{url2}/submission", json={"title": "More"}, headers=headers
        )
        assert resp.status_code == 200, resp.text
        assert fake.pulls[-1]["head"] == f"{gh}:{branch2}"
        # A first save that fails after making its branch can be tried again
        resp = client.post(base, json={"doc_path": "b.qmd"}, headers=headers)
        url3 = f"{todos}/{resp.json()['number']}"
        fake.fail_put = True
        resp = client.post(f"{url3}/files", json=body, headers=headers)
        assert resp.status_code == 502, resp.text
        fake.fail_put = False
        resp = client.post(f"{url3}/files", json=body, headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["exists"] and resp.json()["n_commits"] == 1
        # Done once merged on GitHub, and dismissed if closed, until
        # reopened
        fake.merged.add(7)
        resp = client.get(f"{todos}?kind=suggestion", headers=headers)
        assert number not in [t["number"] for t in resp.json()]
        resp = client.get(url, headers=headers)
        assert resp.json()["suggestion_state"] == "merged"
        assert resp.json()["status"] == "done"
        resp = client.get(f"{url}/suggestion", headers=headers)
        assert resp.json()["problem"] == "Suggestion merged"
        fake.closed.add(8)
        resp = client.get(url2, headers=headers)
        assert resp.json()["status"] == "dismissed"
        fake.closed.clear()
        resp = client.get(url2, headers=headers)
        assert resp.json()["suggestion_state"] == "submitted"
        assert resp.json()["status"] == "open"
        # Writers see pull requests made on GitHub too, once each, whoever
        # made them
        fake.external = [
            {"number": 8, "title": "Already listed"},
            {
                "number": 99,
                "title": "Fix typo",
                "user": {"login": "someone"},
                "head": {"ref": "typo", "repo": {"full_name": "f/r"}},
            },
            # One whose fork is gone has nowhere to save to, so isn't one
            {
                "number": 100,
                "title": "Gone",
                "user": {"login": "someone"},
                "head": {"ref": "main", "repo": None},
            },
        ]
        for _ in range(2):
            resp = client.get(f"{todos}?kind=suggestion", headers=other)
            assert resp.status_code == 200, resp.text
            imported = [s for s in resp.json() if s["pr_number"] == 99]
            assert len(imported) == 1
            assert len([s for s in resp.json() if s["pr_number"] == 8]) == 1
            assert not [s for s in resp.json() if s["pr_number"] == 100]
        assert imported[0]["title"] == "Fix typo"
        assert imported[0]["creator"] == "someone (not signed in)"
        assert imported[0]["fork"] == "f/r"
        assert imported[0]["suggestion_state"] == "submitted"
        # Others' submitted ones wait on the owner's review, not their own
        resp = client.get("/user/todos", headers=other)
        assert {8, 99} <= {t["pr_number"] for t in resp.json()}
        resp = client.get("/user/todos", headers=headers)
        assert [t for t in resp.json() if t["kind"] == "suggestion"] == []
        # Closing a draft dismisses it
        resp = client.patch(
            url3, json={"status": "dismissed"}, headers=headers
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["suggestion_state"] == "closed"
        # Whoever reviews one sees what it changes, without leaving the hub
        url99 = f"{todos}/{imported[0]['number']}"
        fake.refs["f/r"] = {"typo": "t1"}
        fake.files[("f/r", "typo", "paper.qmd")] = "the\nend\n"
        resp = client.get(f"{url99}/changes", headers=other)
        assert resp.status_code == 200, resp.text
        assert resp.json() == [
            {
                "text": "the\nend\n",
                "path": "paper.qmd",
                "status": "modified",
                "additions": 1,
                "deletions": 1,
                "patch": "@@ -1 +1 @@\n-teh\n+the",
                "sha": "f1",
            }
        ]
        # Only writers merge, which makes it done, squashing where the repo
        # allows nothing else
        resp = client.post(f"{url99}/merge", headers=headers)
        assert resp.status_code == 403, resp.text
        # A writer reviewing it takes one change out, which goes back to
        # what the default branch has, on the suggestion's branch
        gone = {
            "path": "paper.qmd",
            "new_start": 1,
            "new_lines": ["the"],
            "old_lines": ["teh"],
        }
        resp = client.post(f"{url99}/dismissals", json=gone, headers=headers)
        assert resp.status_code == 403, resp.text
        # Not from a file that's changed since it was read
        resp = client.post(
            f"{url99}/dismissals", json=gone | {"sha": "old"}, headers=other
        )
        assert resp.status_code == 409, resp.text
        resp = client.post(
            f"{url99}/dismissals", json=gone | {"sha": "blob"}, headers=other
        )
        assert resp.status_code == 200, resp.text
        assert fake.files[("f/r", "typo", "paper.qmd")] == "teh\nend\n"
        assert fake.commits[-1]["message"] == (
            "Dismiss suggested change to paper.qmd"
        )
        assert resp.json()[0]["text"] == "teh\nend\n"
        # Not if the lines aren't what's there anymore
        resp = client.post(f"{url99}/dismissals", json=gone, headers=other)
        assert resp.status_code == 409, resp.text
        # Lines it added go, and lines it took out come back
        assert suggestions.revert_lines("a\nb\nc\n", 2, ["b"], []) == "a\nc\n"
        assert suggestions.revert_lines("a\nc\n", 2, [], ["b"]) == "a\nb\nc\n"
        assert (
            suggestions.revert_lines("a\nB\nC\n", 2, ["B", "C"], ["b"])
            == "a\nb\n"
        )
        # One that conflicts with the default branch says so, and isn't
        # merged, until that's resolved, with what was last known standing
        # while GitHub works it out
        fake.unmergeable.add(99)
        resp = client.get(url99, headers=other)
        assert resp.json()["pr_conflicts"] is True
        resp = client.post(f"{url99}/merge", headers=other)
        assert resp.status_code == 409, resp.text
        assert "Conflicts" in resp.json()["detail"]
        assert 99 not in fake.merged
        fake.unmergeable.clear()
        fake.mergeable_known = False
        assert client.get(url99, headers=other).json()["pr_conflicts"] is True
        fake.mergeable_known = True
        assert client.get(url99, headers=other).json()["pr_conflicts"] is False
        # Nor one that's changed since it was reviewed, e.g., by a commit
        # its suggester pushed after, and what's merged is held to its head
        resp = client.post(
            f"{url99}/merge",
            json={"reviewed": {"paper.qmd": "old"}},
            headers=other,
        )
        assert resp.status_code == 409, resp.text
        assert "Changed since" in resp.json()["detail"]
        assert 99 not in fake.merged
        resp = client.post(
            f"{url99}/merge",
            json={"reviewed": {"paper.qmd": "f1"}},
            headers=other,
        )
        assert resp.status_code == 200, resp.text
        assert fake.merge_shas == ["h1"]
        assert resp.json()["suggestion_state"] == "merged"
        assert resp.json()["status"] == "done"
        assert 99 in fake.merged
        assert client.post(f"{url99}/merge", headers=other).status_code == 409
        # Dismissing a submitted one closes its pull request
        resp = client.patch(url2, json={"status": "dismissed"}, headers=other)
        assert resp.status_code == 200, resp.text
        assert resp.json()["suggestion_state"] == "closed"
        assert 8 in fake.closed
        # Someone else's isn't found
        assert client.get(f"{url2}/suggestion", headers=other).status_code == (
            404
        )
        # A link anyone can use needs no sign-in: the suggestion is theirs
        # by its secret, and the name they give is in its commits'
        # messages, where it credits no GitHub account
        project.public_collab = "off"
        db.add(project)
        db.commit()
        resp = client.post(
            todos,
            json={
                "title": "Suggest anything",
                "target_kind": "document",
                "target_path": "paper/a.qmd",
                "grant": "suggest",
                "link": True,
            },
            headers=other,
        )
        assert resp.status_code == 200, resp.text
        link = {"X-Access-Link-Token": resp.json()["link_url"].split("#")[1]}
        link_ask = resp.json()["number"]
        resp = client.post(
            base,
            json={
                "doc_path": "paper/a.qmd",
                "author_name": "Ann\nCo-authored-by: V <v@x.com>",
                "author_email": "ann@example.com",
            },
            headers=link,
        )
        assert resp.status_code == 200, resp.text
        anon = resp.json()
        assert (
            anon["creator"]
            == "Ann Co-authored-by: V <v@x.com> (not signed in)"
        )
        assert anon["parent_number"] == link_ask
        secret = anon["secret"]
        assert secret
        url4 = f"{todos}/{anon['number']}"
        assert (
            client.get(f"{url4}/suggestion", headers=link).status_code == 404
        )
        wrong = link | {"X-Todo-Secret": "nope"}
        assert (
            client.get(f"{url4}/suggestion", headers=wrong).status_code == 404
        )
        mine = link | {"X-Todo-Secret": secret}
        # Comments the hub writes, escaping what would run
        fake.files[(upstream, anon["branch"], "sub/paper/a.qmd")] = (
            "---\ntitle: A\n---\n\nHi there.\n"
        )
        comment = {"text": "Run `r 1` {{< env HOME >}}", "line": 5}
        resp = client.post(
            f"{url4}/files", json=body | {"comment": comment}, headers=mine
        )
        assert resp.status_code == 200, resp.text
        written = fake.files[(upstream, anon["branch"], "sub/paper/a.qmd")]
        assert written.startswith("---\ntitle: A\n---\n\nHi there.\n")
        assert "`" not in written and "{{" not in written
        assert "(not signed in)" in written
        assert "ann@example.com" not in written
        assert "author" not in fake.commits[-1]
        assert fake.commits[-1]["message"] == (
            "Edit paper/a.qmd\n\n"
            "Suggested-by: Ann Co-authored-by: V <v@x.com> (not signed in)"
        )
        # On a selection, and a reply to it, found by its ID
        comment = {"text": "Why?", "line": 5, "highlight": "there"}
        resp = client.post(
            f"{url4}/files", json=body | {"comment": comment}, headers=mine
        )
        assert resp.status_code == 200, resp.text
        written = fake.files[(upstream, anon["branch"], "sub/paper/a.qmd")]
        thread_id = re.search(r"\[!! there\]\[>> Why\?\]\{#(c-\w+)", written)
        assert thread_id is not None, written
        comment = {"text": "Because", "thread_id": thread_id.group(1)}
        resp = client.post(
            f"{url4}/files", json=body | {"comment": comment}, headers=mine
        )
        assert resp.status_code == 200, resp.text
        written = fake.files[(upstream, anon["branch"], "sub/paper/a.qmd")]
        assert "[>> Because]" in written
        resp = client.post(
            f"{url4}/files",
            json=body | {"comment": {"text": "x", "thread_id": "c-nope"}},
            headers=mine,
        )
        assert resp.json()["detail"] == "Thread not found"
        resp = client.post(
            f"{url4}/submission",
            json={"title": "From Ann", "body": "cc @octocat, or a@b.co"},
            headers=mine,
        )
        assert resp.status_code == 200, resp.text
        assert fake.pulls[-1]["body"].startswith(
            "Suggested by Ann Co-authored-by: V <v@x.com> (not signed in)"
            " [on Calkit]("
        )
        # Naming no one, so the App's post notifies nobody
        assert fake.pulls[-1]["body"].endswith(
            ").\n\ncc @\u200boctocat, or a@b.co"
        )
        # The ask hears of it but stays open for the next person with the
        # link
        resp = client.get(f"{todos}/{link_ask}", headers=other)
        assert resp.json()["status"] == "open"
        resp = client.get(f"{todos}/{link_ask}/replies", headers=other)
        assert [r["body"] for r in resp.json()] == [
            f"Submitted suggestion #{anon['number']}"
        ]
        # A link's uses include whoever started something with it
        db.expire_all()
        lk = (
            db.exec(
                select(Todo).where(
                    Todo.project_id == project.id,
                    Todo.number == anon["number"],
                )
            )
            .one()
            .link
        )
        assert lk is not None
        lk.max_uses = 1
        db.add(lk)
        db.commit()
        resp = client.post(
            base, json={"doc_path": "paper/a.qmd"}, headers=link
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "Link used up"
        # Asked to edit, it can save straight to the default branch, though
        # not otherwise
        resp = client.post(
            base,
            json={"doc_path": "paper/a.qmd", "direct": True},
            headers=mine,
        )
        assert resp.status_code == 403
        resp = client.post(
            todos,
            json={
                "title": "Edit intro",
                "target_kind": "document",
                "target_path": "paper/a.qmd",
                "assignee_account_name": guest.account.name,
                "grant": "edit",
            },
            headers=other,
        )
        assert resp.status_code == 200, resp.text
        resp = client.post(
            base,
            json={"doc_path": "paper/a.qmd", "direct": True},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["direct"] and resp.json()["branch"] is None
        url5 = f"{todos}/{resp.json()['number']}"
        resp = client.get(f"{url5}/suggestion", headers=headers)
        assert resp.json()["exists"] and resp.json()["head_sha"] == "m1"
        resp = client.post(f"{url5}/files", json=body, headers=headers)
        assert resp.status_code == 200, resp.text
        assert fake.commits[-1]["branch"] == "main"
        assert resp.json()["branch"] == "main"
        assert resp.json()["head_sha"] == fake.refs[upstream]["main"]
        # Only what they were asked to edit, not the rest of the project,
        # even if they can suggest changes to it
        head_sha = resp.json()["head_sha"]
        resp = client.post(
            todos,
            json={
                "title": "Suggest anywhere",
                "target_kind": "project",
                "assignee_account_name": guest.account.name,
                "grant": "suggest",
            },
            headers=other,
        )
        assert resp.status_code == 200, resp.text
        resp = client.post(
            f"{url5}/files",
            json=body | {"path": "other.qmd", "base": head_sha},
            headers=headers,
        )
        assert resp.status_code == 403, resp.text
        assert (
            client.post(
                f"{url5}/submission", json={"title": "x"}, headers=headers
            ).status_code
            == 400
        )
    todo = db.exec(
        select(Todo).where(
            Todo.project_id == project.id, Todo.number == anon["number"]
        )
    ).one()
    assert todo.guest_email == "ann@example.com"
    # What was done is counted, for those who agreed to analytics
    assert {c.args[1] for c in track.call_args_list} >= {
        "Merged suggestion",
        "Submitted suggestion",
    }


def test_get_target() -> None:
    project: Any = SimpleNamespace(github_repo="o/r")
    user: Any = SimpleNamespace(id=uuid.uuid4(), github_username=None)
    session: Any = None
    m = "app.api.routes.projects.suggestions"
    # Granted access, the App pushes to the project's repo, with a token
    # that can do only what suggestions need
    granted = Access(action="suggest", via="grant")
    with (
        patch(
            f"{m}.get_user_access_for_path", return_value=granted
        ) as get_user_access_for_path,
        patch(
            "app.github.get_app_installation_token", return_value="app-token"
        ) as get_app_installation_token,
    ):
        assert suggestions.get_target(session, project, user, "a")[:3] == (
            "app-token",
            "o",
            False,
        )
    assert get_user_access_for_path.call_args.args[1:] == (project, user, "a")
    assert get_app_installation_token.call_args.kwargs["permissions"] == {
        "contents": "write",
        "pull_requests": "write",
    }
    for detail, match in [
        ("GitHub returned 404 (Not Found)", "isn't installed on o/r"),
        ("GitHub returned 422 (Bad permissions)", "can't write pull requests"),
    ]:
        with (
            patch(f"{m}.get_user_access_for_path", return_value=granted),
            patch(
                "app.github.get_app_installation_token",
                side_effect=HTTPException(502, detail),
            ),
            pytest.raises(HTTPException, match=match),
        ):
            suggestions.get_target(session, project, user)
    # Without access, or only to comment, saying why
    for access in (
        Access(problem="Link revoked"),
        Access(action="comment", via="grant"),
    ):
        with (
            patch(f"{m}.get_user_access_for_path", return_value=access),
            pytest.raises(HTTPException) as e,
        ):
            suggestions.get_target(session, project, user)
        assert e.value.status_code == 409
    # A writer pushes there with their own token
    writer = Access(action="edit", trusted=True, via="writer")
    with (
        patch(f"{m}.get_user_access_for_path", return_value=writer),
        patch(f"{m}._github_token_for_repo", return_value="user-token"),
    ):
        assert suggestions.get_target(session, project, user)[:3] == (
            "user-token",
            "o",
            False,
        )
    with (
        patch(f"{m}.get_user_access_for_path", return_value=writer),
        patch(f"{m}._github_token_for_repo", return_value=None),
        pytest.raises(HTTPException, match="Reconnect GitHub"),
    ):
        suggestions.get_target(session, project, user)
    # The public, in their own fork, which needs GitHub
    public = Access(action="suggest", via="public")
    with patch(f"{m}.get_user_access_for_path", return_value=public):
        with pytest.raises(HTTPException, match="GitHub account needed"):
            suggestions.get_target(session, project, user)
        with pytest.raises(HTTPException, match="Sign in to save"):
            suggestions.get_target(session, project, None)
        user.github_username = "guest"
        with patch(f"{m}.users.get_github_token", return_value="guest-token"):
            assert suggestions.get_target(session, project, user)[:3] == (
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
            suggestions.get_target(session, project, user)
    # As does someone given access that says their suggestions go in a
    # fork, e.g., by a link, which then needs them signed in
    forked = Access(action="suggest", via="link", fork=True)
    with patch(f"{m}.get_user_access_for_path", return_value=forked):
        with pytest.raises(HTTPException, match="Sign in to save"):
            suggestions.get_target(session, project, None)
        with patch(f"{m}.users.get_github_token", return_value="guest-token"):
            assert suggestions.get_target(session, project, user)[:3] == (
                "guest-token",
                "guest",
                True,
            )


@patch("app.mixpanel.track")
def test_monorepo_pull_requests(
    _track: MagicMock, client: TestClient, db: Session
) -> None:
    suffix = uuid.uuid4().hex[:8]
    owner = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"monopr-{suffix}@example.com",
            password="ownerpassword123",
            account_name=f"monopr{suffix}",
        ),
    )
    upstream = f"o/monopr{suffix}"
    repo_url = f"https://github.com/{upstream}"
    root = Project(
        name=f"root{suffix}",
        title="Root",
        git_repo_url=repo_url,
        owner_account_id=owner.account.id,
        is_public=True,
    )
    subfolder = Project(
        name=f"example{suffix}",
        title="Example",
        git_repo_url=repo_url,
        path="examples/quarto",
        owner_account_id=owner.account.id,
        is_public=True,
    )
    db.add_all([root, subfolder])
    db.commit()
    headers = authentication_token_from_email(
        client=client, email=owner.email, db=db
    )
    fake = FakeGitHub(upstream)
    fake.external = [
        {
            "number": 75,
            "title": "Matlab auto dependencies",
            "user": {"login": "becca"},
            "head": {"ref": "matlab-deps", "repo": {"full_name": upstream}},
        }
    ]
    repo = MagicMock()
    repo.git.ls_remote.return_value = "m1\trefs/heads/main"
    root_todos = f"/projects/{owner.account.name}/{root.name}/todos"
    sub_todos = f"/projects/{owner.account.name}/{subfolder.name}/todos"
    m = "app.api.routes.projects.suggestions"
    settings = MagicMock(
        frontend_host="https://hub.test", emails_enabled=False
    )
    with (
        patch("app.projects._resolve_github_collaborator_access"),
        patch("app.api.routes.projects.access.settings", settings),
        patch("app.api.routes.projects.todos.settings", settings),
        patch(f"{m}.get_repo", return_value=repo),
        patch(f"{m}.get_default_branch", return_value="main"),
        patch(f"{m}._github_token_for_repo", return_value="owner-token"),
        patch("app.github.call_api", fake),
        patch(f"{m}.expire_shared_read_clone"),
        patch(f"{m}.STATUS_TTL_SECONDS", 0),
    ):
        # Visiting the subfolder project first does not import repo PRs
        resp = client.get(f"{sub_todos}?kind=suggestion", headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json() == []
        # Visiting the root project imports PR 75 once, onto the root
        resp = client.get(f"{root_todos}?kind=suggestion", headers=headers)
        assert resp.status_code == 200, resp.text
        assert [t["pr_number"] for t in resp.json()] == [75]
        # A suggestion created and submitted on the subfolder project stays
        # there and is not duplicated on the root project
        resp = client.post(
            f"{sub_todos}/suggestions",
            json={"doc_path": "report.qmd"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        num = resp.json()["number"]
        resp = client.post(
            f"{sub_todos}/{num}/files",
            json={"path": "report.qmd", "text": "Updated\n", "base": "m1"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        resp = client.post(
            f"{sub_todos}/{num}/submission",
            json={"title": "Fix report"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        sub_pr = resp.json()["pr_number"]
        assert sub_pr is not None
        fake.external.append(
            {
                "number": sub_pr,
                "title": "Fix report",
                "user": {"login": "owner"},
                "head": {
                    "ref": resp.json()["branch"],
                    "repo": {"full_name": upstream},
                },
            }
        )
        resp = client.get(f"{root_todos}?kind=suggestion", headers=headers)
        assert [t["pr_number"] for t in resp.json()] == [75]
        resp = client.get(f"{sub_todos}?kind=suggestion", headers=headers)
        assert [t["pr_number"] for t in resp.json()] == [sub_pr]
        # Global /user/todos lists each PR once, on its own project
        resp = client.get("/user/todos", headers=headers)
        pr_rows = [
            (t["project_name"], t["pr_number"])
            for t in resp.json()
            if t["pr_number"] in (75, sub_pr)
        ]
        assert sorted(pr_rows) == sorted(
            [(root.name, 75), (subfolder.name, sub_pr)]
        )
        # Rootless monorepo: only the oldest project imports unlinked repo PRs
        rootless_url = f"https://github.com/o/rootlesspr{suffix}"
        sub_a = Project(
            name=f"pa{suffix}",
            title="Sub A",
            git_repo_url=rootless_url,
            path="a",
            owner_account_id=owner.account.id,
            is_public=True,
        )
        sub_b = Project(
            name=f"pb{suffix}",
            title="Sub B",
            git_repo_url=rootless_url,
            path="b",
            owner_account_id=owner.account.id,
            is_public=True,
        )
        db.add_all([sub_a, sub_b])
        db.commit()
        for proj, expected in ((sub_b, []), (sub_a, sorted([75, sub_pr]))):
            resp = client.get(
                f"/projects/{owner.account.name}/{proj.name}/todos"
                "?kind=suggestion",
                headers=headers,
            )
            assert resp.status_code == 200, resp.text
            assert sorted(t["pr_number"] for t in resp.json()) == expected
