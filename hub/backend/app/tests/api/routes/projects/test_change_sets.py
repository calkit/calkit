"""Tests for ``app.api.routes.projects.change_sets``."""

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
from app.api.routes.projects import change_sets
from app.core import utcnow
from app.models import ChangeSet, CollabRequest, Project, UserCreate
from app.security import hash_refresh_token
from app.tests import authentication_token_from_email, create_random_user


class FakeGitHub:
    """Just enough of GitHub's API for change sets: repos with refs and
    files on them, forks, pull requests, and merges.
    """

    def __init__(self, upstream: str) -> None:
        self.upstream = upstream
        self.refs: dict[str, dict[str, str]] = {upstream: {"main": "m1"}}
        self.merged: set[int] = set()
        self.closed: set[int] = set()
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


def test_project_change_sets(client: TestClient, db: Session) -> None:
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
        title="Change sets",
        git_repo_url=f"https://github.com/o/r{suffix}",
        owner_account_id=owner.account.id,
        is_public=True,
        path="sub",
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

    def make_request(**kwargs: Any) -> str:
        token = uuid.uuid4().hex
        db.add(
            CollabRequest(
                project_id=project.id,
                created_by_user_id=owner.id,
                token_hash=hash_refresh_token(token),
                **kwargs,
            )
        )
        db.commit()
        return token

    def get_request(token: str) -> CollabRequest:
        db.expire_all()
        request = db.exec(
            select(CollabRequest).where(
                CollabRequest.token_hash == hash_refresh_token(token)
            )
        ).one()
        return request

    # Asked to suggest changes, by email
    token = make_request(
        recipient_user_id=guest.id,
        recipient_email=guest.email,
        identity="account",
    )
    fake = FakeGitHub(upstream)
    repo = MagicMock()
    repo.git.ls_remote.return_value = "m1\trefs/heads/main"
    project.current_user_access = "read"
    base = f"/projects/{owner.account.name}/{project.name}/change-sets"
    m = "app.api.routes.projects.change_sets"
    with (
        patch(f"{m}.app.projects.get_project", return_value=project),
        patch(f"{m}.get_repo", return_value=repo),
        patch(f"{m}.get_default_branch", return_value="main"),
        patch(f"{m}._get_app_token", return_value="app-token"),
        patch(f"{m}._get_user_token", return_value=f"{gh}-token"),
        patch(f"{m}._github_token_for_repo", return_value="app-token"),
        patch(f"{m}._call_github", fake),
        patch(f"{m}.expire_shared_read_clone"),
        patch(f"{m}._fetch_from_fork") as fetch_from_fork,
        patch(f"{m}.time.sleep"),
        patch(f"{m}.STATUS_TTL_SECONDS", 0),
    ):
        headers = authentication_token_from_email(
            client=client, email=guest.email, db=db
        )
        other = authentication_token_from_email(
            client=client, email=owner.email, db=db
        )
        assert client.get(base).status_code == 401
        # Starting one numbers it, and makes no branch until it's saved to,
        # so it builds on the default branch
        resp = client.post(
            base,
            json={"doc_path": "paper/a.qmd", "request_token": token},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        cid = resp.json()["id"]
        branch = resp.json()["branch"]
        assert resp.json()["number"] == 1 and resp.json()["secret"] is None
        assert branch == f"calkit/changes/1-{cid.replace('-', '')[:7]}"
        assert resp.json()["request_id"] == str(get_request(token).id)
        assert resp.json()["author"] == guest.account.name
        resp = client.get(f"{base}/{cid}", headers=headers)
        state = resp.json()
        assert state["exists"] is False and state["head_sha"] == "m1"
        assert state["status"] == "open" and state["problem"] is None
        # Answering a request, saving on what was loaded makes its branch in
        # the project's repo, with the file in the project's folder,
        # credited to the editor, and no pull request yet
        body = {"path": "paper/a.qmd", "text": "Hi\n", "base": "m1"}
        resp = client.post(f"{base}/{cid}/files", json=body, headers=headers)
        assert resp.status_code == 200, resp.text
        state = resp.json()
        assert state["exists"] and state["head_sha"] == "c1"
        assert state["fork"] is None and state["pr_number"] is None
        assert fake.files[(upstream, branch, "sub/paper/a.qmd")] == "Hi\n"
        assert fake.commits[0]["message"] == "Edit paper/a.qmd"
        assert fake.commits[0]["author"]["email"] == guest.email
        assert {t for _, p, t in fake.calls if upstream in p} == {"app-token"}
        assert not fake.pulls
        # Saving on a stale head is refused, so others' saves aren't
        # replaced, and a later save goes on the same branch
        resp = client.post(f"{base}/{cid}/files", json=body, headers=headers)
        assert resp.status_code == 409, resp.text
        resp = client.post(
            f"{base}/{cid}/files",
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
                f"{base}/{cid}/files",
                json=body | {"path": path, "base": "c2"},
                headers=headers,
            )
            assert resp.status_code == 400, resp.text
        # Names are escaped, so they can't turn into another path there
        resp = client.post(
            f"{base}/{cid}/files",
            json=body | {"path": "%2egithub/C# x.yml", "base": "c2"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        assert (upstream, branch, "sub/%252egithub/C%23%20x.yml") in fake.files
        fake.ahead[(upstream, branch)].pop()
        fake.refs[upstream][branch] = "c2"
        # Pulling the default branch in, once it's moved
        fake.main_ahead = 2
        resp = client.get(f"{base}/{cid}", headers=headers)
        assert resp.json()["behind"] == 2
        resp = client.post(f"{base}/{cid}/pull", headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["head_sha"] == "merged"
        assert resp.json()["behind"] == 0
        assert resp.json()["n_commits"] == 3
        # Commits made outside the hub count too, e.g., a maintainer's push
        fake.ahead[(upstream, branch)].append("theirs")
        resp = client.get(f"{base}/{cid}", headers=headers)
        assert resp.json()["n_commits"] == 4
        fake.conflict = True
        resp = client.post(f"{base}/{cid}/pull", headers=headers)
        assert resp.status_code == 409
        assert "resolve on GitHub" in resp.json()["detail"]
        fake.conflict = False
        # Submitting opens the pull request, with a note to the owners, and
        # completes the request
        resp = client.post(
            f"{base}/{cid}/submit",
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
        request = get_request(token)
        assert request.status == "completed"
        assert request.completed_by_user_id == guest.id
        # Cancelling the request stops its change sets saving to the
        # project's repo
        request.status = "cancelled"
        db.add(request)
        db.commit()
        resp = client.get(f"{base}/{cid}", headers=headers)
        assert resp.json()["problem"] == "Request cancelled"
        resp = client.post(
            f"{base}/{cid}/files",
            json=body | {"base": resp.json()["head_sha"]},
            headers=headers,
        )
        assert resp.status_code == 409, resp.text
        assert client.post(
            f"{base}/{cid}/pull", headers=headers
        ).status_code == (400)
        request = get_request(token)
        request.status = "accepted"
        db.add(request)
        db.commit()
        # Only as far as the request covers, e.g., a document's folder
        doc_token = make_request(
            recipient_email=guest.email,
            target_kind="document",
            target_path="paper/a.qmd",
        )
        resp = client.post(
            base, json={"request_token": doc_token}, headers=headers
        )
        doc_cid = resp.json()["id"]
        resp = client.post(
            f"{base}/{doc_cid}/files",
            json=body | {"path": "data/x.csv"},
            headers=headers,
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "Request doesn't cover data/x.csv"
        # And only for whoever it's for
        third = authentication_token_from_email(
            client=client, email=f"third-{suffix}@example.com", db=db
        )
        resp = client.post(base, json={"request_token": token}, headers=third)
        assert resp.status_code == 409
        assert resp.json()["detail"] == "Request is for someone else"
        # Unasked, it goes in a fork of the editor's, made on its first save
        # with their own token, and committed as them, asking to as an
        # inbound request
        resp = client.post(base, json={"doc_path": "a.qmd"}, headers=headers)
        cid2 = resp.json()["id"]
        branch2 = resp.json()["branch"]
        assert resp.json()["number"] == 3
        inbound = db.get(CollabRequest, uuid.UUID(resp.json()["request_id"]))
        assert inbound is not None and inbound.direction == "inbound"
        assert inbound.target_path == "a.qmd"
        resp = client.post(f"{base}/{cid2}/files", json=body, headers=headers)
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
        resp = client.post(f"{base}/{cid2}/pull", headers=headers)
        assert resp.status_code == 200, resp.text
        assert ("POST", f"/repos/{gh}/r/merge-upstream", f"{gh}-token") in (
            fake.calls
        )
        resp = client.post(
            f"{base}/{cid2}/submit", json={"title": "More"}, headers=headers
        )
        assert resp.status_code == 200, resp.text
        assert fake.pulls[-1]["head"] == f"{gh}:{branch2}"
        # A first save that fails after making its branch can be tried again
        resp = client.post(base, json={"doc_path": "b.qmd"}, headers=headers)
        cid3 = resp.json()["id"]
        fake.fail_put = True
        resp = client.post(f"{base}/{cid3}/files", json=body, headers=headers)
        assert resp.status_code == 502, resp.text
        fake.fail_put = False
        resp = client.post(f"{base}/{cid3}/files", json=body, headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["exists"] and resp.json()["n_commits"] == 1
        # Listed, latest first, catching up with pull requests merged on
        # GitHub, until archived, and only writers see everyone's
        resp = client.get(base, headers=headers)
        assert [s["id"] for s in resp.json()] == [cid3, cid2, doc_cid, cid]
        fake.merged.add(7)
        # Done once merged, so no longer listed as open
        resp = client.get(base, headers=headers)
        assert [s["status"] for s in resp.json()] == [
            "open",
            "submitted",
            "open",
        ]
        resp = client.get(f"{base}/{cid}", headers=headers)
        assert resp.json()["status"] == "merged"
        assert resp.json()["archived"]
        resp = client.get(f"{base}/{cid}", headers=headers)
        assert resp.json()["problem"] == "Change set merged"
        # Merged before being finished, its link's request too, which is
        # done once an answer is accepted, though its link still works
        link_token = make_request(action="comment", identity="anyone")
        link = get_request(link_token)
        early = ChangeSet(
            project_id=project.id,
            number=50,
            user_id=guest.id,
            request_id=link.id,
            status="merged",
            pr_number=50,
            branch="early",
        )
        db.add(early)
        db.commit()
        resp = client.get(base, headers=headers)
        assert str(early.id) not in [s["id"] for s in resp.json()]
        db.refresh(early)
        assert early.archived is not None
        assert get_request(link_token).status == "completed"
        resp = client.post(
            base, json={"request_token": link_token}, headers=headers
        )
        assert resp.status_code == 200, resp.text
        db.delete(early)
        db.delete(db.get(ChangeSet, uuid.UUID(resp.json()["id"])))
        db.commit()
        # Closed on GitHub, then reopened
        fake.closed.add(8)
        resp = client.get(f"{base}/{cid2}", headers=headers)
        assert resp.json()["status"] == "closed"
        fake.closed.clear()
        resp = client.get(f"{base}/{cid2}", headers=headers)
        assert resp.json()["status"] == "submitted"
        assert client.get(
            f"{base}?everyone=true", headers=headers
        ).status_code == (403)
        # Writers see everyone's, including pull requests made on GitHub,
        # once each, whoever made them
        project.current_user_access = "write"
        fake.external = [
            {"number": 8, "title": "Already listed"},
            {
                "number": 99,
                "title": "Fix typo",
                "user": {"login": "someone"},
                "head": {"ref": "typo", "repo": {"full_name": "f/r"}},
            },
        ]
        for _ in range(2):
            resp = client.get(f"{base}?everyone=true", headers=other)
            assert resp.status_code == 200, resp.text
            imported = [s for s in resp.json() if s["pr_number"] == 99]
            assert len(imported) == 1
            assert len([s for s in resp.json() if s["pr_number"] == 8]) == 1
        assert imported[0]["title"] == "Fix typo"
        assert imported[0]["author"] == "someone"
        assert imported[0]["fork"] == "f/r"
        assert imported[0]["status"] == "submitted"
        project.current_user_access = "read"
        # Others' submitted ones wait on the owner's review, not their own
        resp = client.get("/user/change-sets/to-review", headers=other)
        assert resp.status_code == 200, resp.text
        assert {s["pr_number"] for s in resp.json()} == {8, 99}
        assert resp.json()[0]["project_name"] == project.address
        resp = client.get("/user/change-sets/to-review", headers=headers)
        assert resp.json() == []
        resp = client.get(
            f"{base}?request_id={get_request(token).id}", headers=headers
        )
        assert [s["id"] for s in resp.json()] == [cid]
        # Archiving one whose work is done, which keeps it in the history,
        # renaming, and bringing one back
        resp = client.patch(
            f"{base}/{cid}",
            json={"archived": True, "title": "Typos"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["archived"] and resp.json()["title"] == "Typos"
        resp = client.get(base, headers=headers)
        assert [s["id"] for s in resp.json()] == [cid3, cid2, doc_cid]
        resp = client.get(f"{base}?archived=true", headers=headers)
        assert [s["id"] for s in resp.json()] == [cid]
        resp = client.patch(
            f"{base}/{cid}", json={"archived": False}, headers=headers
        )
        assert resp.json()["archived"] is None
        # Closing one that wasn't submitted archives it
        resp = client.delete(f"{base}/{cid3}", headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "closed" and resp.json()["archived"]
        resp = client.delete(f"{base}/{cid}", headers=headers)
        assert resp.status_code == 400
        # Someone else's isn't found
        assert client.get(f"{base}/{cid2}", headers=other).status_code == 404
        resp = client.patch(
            f"{base}/{cid2}", json={"archived": True}, headers=other
        )
        assert resp.status_code == 404
        # A link anyone can answer needs no sign-in: the change set is
        # theirs by its secret, and the name and email they give are in
        # its commits' messages, where they credit no GitHub account
        resp = client.post(
            base, json={"request_token": make_request(action="edit")}
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "Sign in to answer"
        # One for an account can be answered first, signing in to submit,
        # which makes it theirs
        later_token = make_request(
            recipient_email="later@example.com",
            identity="account",
            target_kind="document",
            target_path="paper/a.qmd",
        )
        resp = client.post(
            base,
            json={"doc_path": "paper/a.qmd", "request_token": later_token},
        )
        assert resp.status_code == 200, resp.text
        url = f"{base}/{resp.json()['id']}"
        mine = {"X-Change-Set-Secret": resp.json()["secret"]}
        resp = client.post(f"{url}/files", json=body, headers=mine)
        assert resp.status_code == 200, resp.text
        resp = client.post(f"{url}/submit", json={"title": "L"}, headers=mine)
        assert resp.status_code == 409
        assert resp.json()["detail"] == "Sign in to submit"
        resp = client.post(
            f"{url}/submit", json={"title": "L"}, headers=mine | headers
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["user_id"] == str(guest.id)
        assert fake.pulls[-1]["body"] == (
            f"Suggested by {guest.account.name} on Calkit."
        )
        later = get_request(later_token)
        assert later.status == "completed"
        assert later.completed_by_user_id == guest.id
        assert client.get(url, headers=headers).status_code == 200
        assert client.get(url, headers=mine).status_code == 404
        resp = client.post(
            base,
            json={"request_token": make_request(identity="anyone")},
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "Sign in to answer"
        open_token = make_request(
            identity="anyone",
            action="comment",
            target_kind="document",
            target_path="paper/a.qmd",
        )
        resp = client.post(
            base,
            json={
                "doc_path": "paper/a.qmd",
                "request_token": open_token,
                "author_name": "Ann",
                "author_email": "ann@example.com",
            },
        )
        assert resp.status_code == 200, resp.text
        anon = resp.json()
        assert anon["user_id"] is None and anon["author"] == "Ann"
        secret = anon["secret"]
        assert secret
        url = f"{base}/{anon['id']}"
        assert client.get(url).status_code == 404
        wrong = {"X-Change-Set-Secret": "nope"}
        assert client.get(url, headers=wrong).status_code == 404
        mine = {"X-Change-Set-Secret": secret}
        # Only comments, which the hub writes, escaping what would run,
        # since its pull request runs in CI
        fake.files[(upstream, anon["branch"], "sub/paper/a.qmd")] = (
            "---\ntitle: A\n---\n\nHi there.\n"
        )
        resp = client.post(
            f"{url}/files", json=body | {"text": "Bye\n"}, headers=mine
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "Only comments can be saved"
        resp = client.post(
            f"{url}/files",
            json=body | {"path": "run.py", "comment": {"text": "x"}},
            headers=mine,
        )
        assert resp.json()["detail"] == "Request doesn't cover run.py"
        comment = {"text": "Run `r 1` {{< env HOME >}}", "line": 5}
        resp = client.post(
            f"{url}/files", json=body | {"comment": comment}, headers=mine
        )
        assert resp.status_code == 200, resp.text
        written = fake.files[(upstream, anon["branch"], "sub/paper/a.qmd")]
        assert written.startswith("---\ntitle: A\n---\n\nHi there.\n")
        assert "`" not in written and "{{" not in written
        assert 'author="Ann (not signed in)"' in written
        assert "ann@example.com" not in written
        assert "author" not in fake.commits[-1]
        assert fake.commits[-1]["message"] == (
            "Edit paper/a.qmd\n\nSuggested-by: Ann (not signed in)"
        )
        # On a selection, and a reply to it, found by its ID
        comment = {"text": "Why?", "line": 5, "highlight": "there"}
        resp = client.post(
            f"{url}/files", json=body | {"comment": comment}, headers=mine
        )
        assert resp.status_code == 200, resp.text
        written = fake.files[(upstream, anon["branch"], "sub/paper/a.qmd")]
        thread_id = re.search(r"\[!! there\]\[>> Why\?\]\{#(c-\w+)", written)
        assert thread_id is not None, written
        comment = {"text": "Because", "thread_id": thread_id.group(1)}
        resp = client.post(
            f"{url}/files", json=body | {"comment": comment}, headers=mine
        )
        assert resp.status_code == 200, resp.text
        written = fake.files[(upstream, anon["branch"], "sub/paper/a.qmd")]
        assert "[>> Because]" in written
        resp = client.post(
            f"{url}/files",
            json=body | {"comment": {"text": "x", "thread_id": "c-nope"}},
            headers=mine,
        )
        assert resp.json()["detail"] == "Thread not found"
        # A name stays on one line, so it can't add trailers, and a link's
        # uses include its change sets
        once = make_request(
            identity="anyone",
            action="comment",
            target_kind="document",
            target_path="paper/a.qmd",
            max_uses=1,
        )
        resp = client.post(
            base,
            json={
                "doc_path": "paper/a.qmd",
                "request_token": once,
                "author_name": "X\nCo-authored-by: V <v@x.com>",
            },
        )
        assert resp.json()["author"] == "X Co-authored-by: V <v@x.com>"
        resp = client.post(
            base, json={"doc_path": "paper/a.qmd", "request_token": once}
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "Request used up"
        # Open links stay open for others
        resp = client.post(
            f"{url}/submit", json={"title": "From Ann"}, headers=mine
        )
        assert resp.status_code == 200, resp.text
        assert fake.pulls[-1]["body"] == (
            "Suggested by Ann (not signed in) on Calkit."
        )
        assert get_request(open_token).status == "pending"
        # One open to anyone who can read the project, with no link, is
        # known by its ID, and answered in a fork, never anonymously, so CI
        # runs it as an outsider's, but one to view isn't answered at all
        open_request = CollabRequest(
            project_id=project.id, identity="anyone", action="comment"
        )
        db.add(open_request)
        db.commit()
        author = {"author_name": "Bo", "author_email": "bo@example.com"}
        open_body = {
            "doc_path": "paper/a.qmd",
            "request_id": str(open_request.id),
        }
        resp = client.post(base, json=open_body | author)
        assert resp.status_code == 409
        assert resp.json()["detail"] == "Open requests need GitHub sign-in"
        open_request.identity = "github"
        db.add(open_request)
        db.commit()
        resp = client.post(base, json=open_body, headers=headers)
        assert resp.status_code == 200, resp.text
        assert resp.json()["request_id"] == str(open_request.id)
        view_token = make_request(identity="anyone", action="view")
        resp = client.post(base, json={"request_token": view_token, **author})
        assert resp.status_code == 409
        assert resp.json()["detail"] == "Request is to view"
        # Asked to edit, it can save straight to the default branch, which
        # completes the request, though not otherwise
        resp = client.post(
            base,
            json={"request_token": token, "direct": True},
            headers=headers,
        )
        assert resp.status_code == 403
        edit_token = make_request(recipient_email=guest.email, action="edit")
        resp = client.post(
            base,
            json={
                "doc_path": "paper/a.qmd",
                "request_token": edit_token,
                "direct": True,
            },
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["direct"] and resp.json()["branch"] == ""
        url = f"{base}/{resp.json()['id']}"
        resp = client.get(url, headers=headers)
        assert resp.json()["exists"] and resp.json()["head_sha"] == "m1"
        resp = client.post(f"{url}/files", json=body, headers=headers)
        assert resp.status_code == 200, resp.text
        assert fake.commits[-1]["branch"] == "main"
        assert resp.json()["branch"] == "main"
        assert resp.json()["head_sha"] == fake.refs[upstream]["main"]
        assert get_request(edit_token).status == "completed"
        assert (
            client.post(
                f"{url}/submit", json={"title": "x"}, headers=headers
            ).status_code
            == 400
        )
    record = db.get(ChangeSet, uuid.UUID(anon["id"]))
    assert record is not None and record.author_email == "ann@example.com"


def test_get_target() -> None:
    project: Any = SimpleNamespace(
        github_repo="o/r", current_user_access="read"
    )
    user: Any = SimpleNamespace(id=uuid.uuid4(), github_username=None)
    m = "app.api.routes.projects.change_sets"
    session: Any = None
    request: Any = SimpleNamespace(
        direction="outbound", identity="account", action="suggest"
    )
    # Answering a request, the App pushes to the project's repo, with a
    # token that can do only what change sets need
    with (
        patch(f"{m}.check_request") as check_request,
        patch(
            f"{m}.github.get_app_installation_token", return_value="app-token"
        ) as get_app_installation_token,
    ):
        assert change_sets._get_target(
            session, project, user, request, "a"
        ) == (
            "app-token",
            "o",
            False,
        )
    assert check_request.call_args.args[1:] == (request, user, "a")
    assert get_app_installation_token.call_args.kwargs["permissions"] == {
        "contents": "write",
        "pull_requests": "write",
    }
    for detail, match in [
        ("GitHub returned 404 (Not Found)", "isn't installed on o/r"),
        ("GitHub returned 422 (Bad permissions)", "can't write pull requests"),
    ]:
        with (
            patch(f"{m}.check_request"),
            patch(
                f"{m}.github.get_app_installation_token",
                side_effect=HTTPException(502, detail),
            ),
            pytest.raises(HTTPException, match=match),
        ):
            change_sets._get_target(session, project, user, request)
    # One that no longer stands, e.g., cancelled, doesn't
    with (
        patch(
            f"{m}.check_request",
            side_effect=HTTPException(409, "Request cancelled"),
        ),
        pytest.raises(HTTPException, match="Request cancelled"),
    ):
        change_sets._get_target(session, project, user, request)
    # A writer pushes there with their own token, as for their other
    # writes, whatever they're answering
    project.current_user_access = "write"
    with patch(f"{m}._github_token_for_repo", return_value="user-token"):
        assert change_sets._get_target(session, project, user, request) == (
            "user-token",
            "o",
            False,
        )
    with (
        patch(f"{m}._github_token_for_repo", return_value=None),
        pytest.raises(HTTPException, match="Reconnect GitHub"),
    ):
        change_sets._get_target(session, project, user, None)
    project.current_user_access = "read"
    # Otherwise, or for a request for GitHub users, it's the editor's own
    # fork, which needs GitHub
    grants: list[Any] = [
        None,
        SimpleNamespace(**vars(request) | {"identity": "github"}),
    ]
    for grant in grants:
        with patch(f"{m}.check_request"):
            with pytest.raises(HTTPException, match="GitHub account needed"):
                change_sets._get_target(session, project, user, grant)
            with pytest.raises(HTTPException, match="Sign in to save"):
                change_sets._get_target(session, project, None, grant)
    user.github_username = "guest"
    with patch(f"{m}.users.get_github_token", return_value="guest-token"):
        assert change_sets._get_target(session, project, user, None) == (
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
        change_sets._get_target(session, project, user, None)
