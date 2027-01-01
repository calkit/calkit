"""Tests for app.api.routes.projects.core endpoints."""

import base64
import hashlib
import io
import json
import os
import posixpath
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import ANY, MagicMock, patch
from urllib.parse import urlsplit

import git
import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient
from sqlmodel import Session, delete, select

import app.index
import app.storage
from app import projects as projects_module
from app import users, zotero
from app.api.routes.projects.core import (
    _normalize_artifact_file_path,
    get_project_comments,
    get_project_issues,
    make_comment_issue_footer,
)
from app.config import settings
from app.core import ryaml
from app.models import (
    OverleafLink,
    Project,
    ProjectGoogleFile,
    ProjectGoogleFileGrant,
    User,
    UserCreate,
)
from app.models.core import (
    ROLE_IDS,
    Account,
    ContentsItem,
    ProjectAccessLink,
    ProjectFormerLocation,
    ProjectPartAccess,
    UserProjectAccess,
)
from app.models.releases import Release, ReleaseShareToken
from app.pipeline import PipelineAtRef
from app.pipeline import StageStatus as PipelineStageStatus
from app.projects import CkInfoAndOuts
from app.security import hash_refresh_token
from app.tests import authentication_token_from_email, create_random_user


def test_get_project_contents_forwards_ref(client: TestClient) -> None:
    fake_project = SimpleNamespace(path=None)
    fake_repo = SimpleNamespace()
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ) as mock_get_project,
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=fake_repo,
        ) as mock_get_repo,
        patch(
            "app.api.routes.projects.core.app.projects.get_contents_from_repo",
            return_value={
                "name": "README.md",
                "path": "README.md",
                "type": "file",
                "size": 12,
                "in_repo": True,
                "content": "hello world\n",
                "dir_items": None,
            },
        ) as mock_get_contents,
        patch(
            "app.api.routes.projects.core.resolve_commit_sha",
            return_value="a" * 40,
        ) as mock_resolve_commit,
    ):
        response = client.get(
            (
                "/projects/test-owner/test-project/contents"
                "?path=README.md&ref=v1.2.3"
            )
        )
    assert response.status_code == 200
    assert response.json()["path"] == "README.md"
    # The commit the ref resolved to comes back, so an import can pin it
    assert response.json()["commit_sha"] == "a" * 40
    mock_resolve_commit.assert_called_once_with(fake_repo, "v1.2.3")
    mock_get_project.assert_called_once_with(
        owner_name="test-owner",
        project_name="test-project",
        session=ANY,
        current_user=None,
        min_access_level="read",
    )
    # The API route must forward the selected ref to repo/content helpers
    assert mock_get_repo.call_count == 1
    repo_call = mock_get_repo.call_args.kwargs
    assert repo_call["project"] is fake_project
    assert repo_call["user"] is None
    assert repo_call["session"] is not None
    assert repo_call["ttl"] is not None
    assert repo_call["ref"] == "v1.2.3"
    # The ref must also be forwarded to get_contents_from_repo so it reads
    # the file tree at the requested snapshot, not the current HEAD
    assert mock_get_contents.call_count == 1
    contents_call = mock_get_contents.call_args.kwargs
    assert contents_call["project"] is fake_project
    assert contents_call["repo"] is fake_repo
    assert contents_call["path"] == "README.md"
    assert contents_call["ref"] == "v1.2.3"


def test_get_project_content_paths_merges_git_and_dvc(
    client: TestClient,
) -> None:
    fake_project = SimpleNamespace(path=None)
    fake_repo = SimpleNamespace(
        git=SimpleNamespace(
            ls_files=lambda: (
                "README.md\nfigs/plot.png.dvc\n.dvc/config\nscripts/run.py"
            )
        )
    )
    dvc_outs = {"figs/plot.png": {"type": "file"}, "data": {"type": "dir"}}
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.app.projects.get_repo_tree_for_ref",
            return_value=SimpleNamespace(is_file=lambda path: False),
        ),
        patch(
            "app.api.routes.projects.core.app.projects"
            ".get_ck_info_and_dvc_outs_from_tree",
            return_value=CkInfoAndOuts({}, dvc_outs, {}, {}),
        ),
    ):
        response = client.get(
            "/projects/test-owner/test-project/contents-paths"
        )
    assert response.status_code == 200
    paths = response.json()
    # DVC output's real path is included; its .dvc pointer is dropped.
    assert "figs/plot.png" in paths
    assert "figs/plot.png.dvc" not in paths
    # .dvc internals and DVC dir outputs are excluded; plain git files kept.
    assert ".dvc/config" not in paths
    assert "data" not in paths
    assert "README.md" in paths
    assert "scripts/run.py" in paths
    # Sorted for stable display.
    assert paths == sorted(paths)


def test_get_project_file_history_endpoint(client: TestClient) -> None:
    fake_project = SimpleNamespace(path=None)
    fake_repo = SimpleNamespace()
    fake_history = [
        {
            "hash": "abc" * 13 + "abcd",
            "short_hash": "abc1234",
            "message": "Update figure\n",
            "author": "Test User",
            "author_email": "test@example.com",
            "timestamp": "2026-01-01T00:00:00+00:00",
            "committed_date": 1735689600,
            "parent_hashes": [],
            "summary": "Update figure",
        }
    ]
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=fake_repo,
        ),
        patch(
            "app.api.routes.projects.core.get_file_history",
            return_value=fake_history,
        ),
    ):
        response = client.get(
            "/projects/test-owner/test-project"
            "/git/file-history?path=figures/my-figure.png"
        )
    assert response.status_code == 200
    # Endpoint should proxy through the git history payload unchanged
    data = response.json()
    assert isinstance(data, list)
    assert len(data) == 1
    assert data[0]["short_hash"] == "abc1234"


def test_get_project_file_history_rejects_absolute_path(
    client: TestClient,
) -> None:
    response = client.get(
        "/projects/test-owner/test-project/git/file-history?path=/etc/passwd"
    )
    assert response.status_code == 400


def test_get_project_file_history_rejects_traversal(
    client: TestClient,
) -> None:
    response = client.get(
        "/projects/test-owner/test-project"
        "/git/file-history?path=../secrets.txt"
    )
    assert response.status_code == 400


def test_project_routes_are_case_insensitive(client: TestClient) -> None:
    fake_project = SimpleNamespace(is_public=True)
    fake_repo = SimpleNamespace()
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ) as mock_get_project,
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=fake_repo,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_contents_from_repo",
            return_value={
                "name": "README.md",
                "path": "README.md",
                "type": "file",
                "size": 12,
                "in_repo": True,
                "content": "hello world\n",
                "dir_items": None,
            },
        ),
    ):
        response = client.get(
            "/projects/MyOrg/My-Project/contents?path=README.md"
        )
    assert response.status_code == 200
    mock_get_project.assert_called_once_with(
        owner_name="MyOrg",
        project_name="My-Project",
        session=ANY,
        current_user=None,
        min_access_level="read",
    )


def test_comment_artifact_route_and_label() -> None:
    from app.api.routes.projects.core import (
        comment_artifact_label,
        comment_artifact_route,
    )

    # A question is identified by number and has a page of its own;
    # everything else is a path on a section page.
    assert comment_artifact_route("question", "3") == "questions/3"
    assert comment_artifact_label("question", "3") == "question 3"
    assert comment_artifact_route("release", "v1 0") == "releases/v1%200"
    assert (
        comment_artifact_route("figure", "figures/x.png")
        == "figures?path=figures%2Fx.png"
    )
    assert comment_artifact_label("figure", "figures/x.png") == "figures/x.png"
    # An unknown type falls back to the files page.
    assert comment_artifact_route(None, "a.txt") == "files?path=a.txt"


def test_get_project_comments_uses_all_results() -> None:
    fake_project = SimpleNamespace(id="project-id")
    fake_comment = SimpleNamespace(id="comment-id")

    class ExecResult:
        def __init__(self) -> None:
            self.all_called = False

        def all(self):
            self.all_called = True
            return [fake_comment]

    class FakeSession:
        def __init__(self) -> None:
            self.exec_result = ExecResult()

        def exec(self, _query):
            return self.exec_result

    session = FakeSession()
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core._sync_github_issue_resolutions"
        ) as mock_sync,
    ):
        comments = get_project_comments(
            owner_name="test-owner",
            project_name="test-project",
            current_user=None,
            session=session,  # type: ignore
            artifact_type="publication",
            artifact_path="paper/main.pdf",
        )
    assert session.exec_result.all_called is True
    assert comments == [fake_comment]
    mock_sync.assert_called_once_with(session, [fake_comment], None)


def test_get_project_issues_marks_pull_requests() -> None:
    fake_project = SimpleNamespace(id="project-id", github_repo="me/proj")
    linked = SimpleNamespace(
        external_url="https://github.com/me/proj/issues/2",
        artifact_type="figure",
        artifact_path="figures/a.png",
    )
    session = SimpleNamespace(
        exec=lambda _query: SimpleNamespace(all=lambda: [linked])
    )
    gh_items = [
        {
            "id": n,
            "number": n,
            "html_url": f"https://github.com/me/proj/{kind}/{n}",
            "user": {"login": "me"},
            "state": "open",
            "title": f"Item {n}",
            "body": None,
            **({"pull_request": {}} if kind == "pull" else {}),
        }
        for n, kind in [(3, "pull"), (2, "issues")]
    ]
    resp = SimpleNamespace(status_code=200, json=lambda: gh_items)
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.requests.get", return_value=resp
        ) as mock_get,
    ):
        issues = get_project_issues(
            owner_name="me",
            project_name="proj",
            current_user=None,
            session=session,  # type: ignore
        )
    # Pull requests stay in the list, in GitHub's order, marked as such
    assert [(i.number, i.is_pull_request) for i in issues] == [
        (3, True),
        (2, False),
    ]
    assert issues[1].artifact_path == "figures/a.png"
    assert issues[0].artifact_path is None
    # GitHub does the paging
    assert mock_get.call_args.kwargs["params"] == dict(
        page=1, per_page=30, state="open"
    )


def _make_fake_blob(path: str) -> SimpleNamespace:
    """Return a minimal git blob-like object for auto-detection tests."""
    return SimpleNamespace(type="blob", path=path)


def test_get_project_figures_paginates(client: TestClient) -> None:
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        id="00000000-0000-0000-0000-000000000001",
        owner_account_name="test-owner",
        address="test-project",
        name="test-project",
        file_locks=[],
    )
    fake_tree = SimpleNamespace(is_file=lambda path: False)
    paths = [f"figures/fig{i}.png" for i in range(5)]
    blobs = [_make_fake_blob(p) for p in paths]
    fake_commit = SimpleNamespace()
    fake_commit.tree = SimpleNamespace(traverse=lambda: iter(blobs))
    fake_repo = SimpleNamespace()
    fake_repo.head = SimpleNamespace(commit=fake_commit)
    fake_contents = ContentsItem(
        name="fig",
        path="fig",
        type="file",
        size=0,
        in_repo=True,
        content=None,
        url=None,
        storage=None,
    )
    url = "/projects/test-owner/test-project/figures"
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=fake_repo,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={},
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_repo_tree_for_ref",
            return_value=fake_tree,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_and_dvc_outs_from_tree",
            return_value=CkInfoAndOuts({}, {}, {}, {}),
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_contents_from_tree",
            return_value=fake_contents,
        ) as mock_contents,
    ):
        first = client.get(f"{url}?limit=2&offset=0")
        # Content is resolved only for the page, not the whole project. This
        # is the property that keeps the endpoint from scaling with the
        # project's figure count.
        assert mock_contents.call_count == 2
        mock_contents.reset_mock()
        second = client.get(f"{url}?limit=2&offset=2")
        assert mock_contents.call_count == 2
        mock_contents.reset_mock()
        last = client.get(f"{url}?limit=2&offset=4")
        assert mock_contents.call_count == 1
        past_end = client.get(f"{url}?limit=2&offset=10")
        overshoot = client.get(f"{url}?limit=100&offset=0")
    # Every page reports the same total so the client can page through.
    for resp in (first, second, last, past_end, overshoot):
        assert resp.status_code == 200
        assert resp.json()["total"] == 5
    assert [f["path"] for f in first.json()["items"]] == paths[:2]
    assert [f["path"] for f in second.json()["items"]] == paths[2:4]
    assert [f["path"] for f in last.json()["items"]] == paths[4:]
    assert past_end.json()["items"] == []
    assert [f["path"] for f in overshoot.json()["items"]] == paths
    assert first.json()["limit"] == 2
    assert first.json()["offset"] == 0
    # Out-of-range paging values are rejected rather than silently clamped.
    assert client.get(f"{url}?limit=0").status_code == 422
    assert client.get(f"{url}?limit=101").status_code == 422
    assert client.get(f"{url}?offset=-1").status_code == 422


def test_get_project_figures_search_content_and_single(
    client: TestClient,
) -> None:
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        id="00000000-0000-0000-0000-000000000001",
        owner_account_name="test-owner",
        address="test-project",
        name="test-project",
        file_locks=[],
    )
    paths = [f"figures/plot{i}.png" for i in range(30)]
    paths += ["figures/nested/histogram.png"]
    blobs = [_make_fake_blob(p) for p in paths]
    fake_repo = SimpleNamespace(
        head=SimpleNamespace(
            commit=SimpleNamespace(
                tree=SimpleNamespace(traverse=lambda: iter(blobs))
            )
        )
    )
    fake_contents = ContentsItem(
        name="fig",
        path="fig",
        type="file",
        size=0,
        in_repo=True,
        content="Zm9v",
        url="https://example.com/fig.png",
        storage="git",
    )
    url = "/projects/test-owner/test-project/figures"
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=fake_repo,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={},
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_repo_tree_for_ref",
            return_value=SimpleNamespace(is_file=lambda path: False),
        ),
        patch(
            "app.api.routes.projects.core.app.projects."
            "get_ck_info_and_dvc_outs_from_tree",
            return_value=CkInfoAndOuts({}, {}, {}, {}),
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_contents_from_tree",
            return_value=fake_contents,
        ) as mock_contents,
    ):
        # Search spans the whole project, not just the current page: the only
        # match here is discovered well past the first page of 20.
        matched = client.get(f"{url}?q=histogram&limit=20&offset=0")
        # Matching is case-insensitive and substring-based.
        upper = client.get(f"{url}?q=HISTO&limit=20&offset=0")
        none_found = client.get(f"{url}?q=nothing-matches-this")
        # A whitespace-only query means no filter at all.
        blank = client.get(f"{url}?q=%20%20&limit=100&offset=0")
        mock_contents.reset_mock()
        # Metadata-only listings never touch object storage.
        without = client.get(f"{url}?include_content=false&limit=5")
        assert mock_contents.call_count == 0
        with_content = client.get(f"{url}?include_content=true&limit=5")
        assert mock_contents.call_count == 5
        # A single figure resolves even though it is auto-detected rather
        # than declared in calkit.yaml, and its nested path needs the route's
        # path convertor to match at all.
        found = client.get(f"{url}/figures/nested/histogram.png")
        missing = client.get(f"{url}/figures/not-a-figure.png")
    assert [f["path"] for f in matched.json()["items"]] == [
        "figures/nested/histogram.png"
    ]
    # `total` describes the filtered set so the client pages through matches.
    assert matched.json()["total"] == 1
    assert [f["path"] for f in upper.json()["items"]] == [
        "figures/nested/histogram.png"
    ]
    assert none_found.json()["items"] == []
    assert none_found.json()["total"] == 0
    assert blank.json()["total"] == len(paths)
    # Same figures in the same order either way, just without the bytes.
    assert without.status_code == 200
    assert [f["path"] for f in without.json()["items"]] == paths[:5]
    assert without.json()["total"] == len(paths)
    assert all(f["content"] is None for f in without.json()["items"])
    assert all(f["url"] is None for f in without.json()["items"])
    assert all(f["content"] == "Zm9v" for f in with_content.json()["items"])
    assert found.status_code == 200
    assert found.json()["path"] == "figures/nested/histogram.png"
    assert found.json()["content"] == "Zm9v"
    # Auto-detected figures get a title derived from their path.
    assert found.json()["title"]
    assert missing.status_code == 404


def test_get_project_figures_autodetects_deeply_nested(
    client: TestClient,
) -> None:
    """Figures inside a 'figures' dir at any depth must be auto-detected."""
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        id="00000000-0000-0000-0000-000000000001",
        owner_account_name="test-owner",
        address="test-project",
        name="test-project",
        file_locks=[],
    )
    fake_tree = SimpleNamespace(is_file=lambda path: False)
    # Blobs that should be detected: file is inside a 'figures' directory
    # at various depths.
    detected_paths = [
        "figures/plot.png",  # direct child
        "results/figures/plot.png",  # one extra level
        "figures/something/else/55/fig.png",  # deeply nested
        "publications/paper1/figures/result.png",  # publications sub-tree
    ]
    # Blobs that must NOT be detected.
    ignored_paths = [
        "data/output.png",  # parent dir not in FIGURE_DIRS
        "plot.png",  # no parent directory at all
        ".calkit/figures/hidden.png",  # hidden directory
        "figures/plot.txt",  # unsupported extension
    ]
    blobs = [_make_fake_blob(p) for p in detected_paths + ignored_paths]
    fake_commit = SimpleNamespace()
    fake_commit.tree = SimpleNamespace(traverse=lambda: iter(blobs))
    fake_repo = SimpleNamespace()
    fake_repo.head = SimpleNamespace(commit=fake_commit)
    # fake_contents is returned by the mocked get_contents_from_tree for each
    # auto-detected figure, providing the content/url/storage fields the
    # endpoint attaches to every figure dict.
    fake_contents = ContentsItem(
        name="fig",
        path="fig",
        type="file",
        size=0,
        in_repo=True,
        content=None,
        url=None,
        storage=None,
    )
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=fake_repo,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={},
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_repo_tree_for_ref",
            return_value=fake_tree,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_and_dvc_outs_from_tree",
            return_value=CkInfoAndOuts({}, {}, {}, {}),
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_contents_from_tree",
            return_value=fake_contents,
        ),
    ):
        response = client.get(
            "/projects/test-owner/test-project/figures?limit=100"
        )
    assert response.status_code == 200
    returned_figures = response.json()["items"]
    returned_paths = {fig["path"] for fig in returned_figures}
    for path in detected_paths:
        assert path in returned_paths, f"Expected {path!r} to be detected"
    for path in ignored_paths:
        assert path not in returned_paths, f"Expected {path!r} to be ignored"
    # Titles must use sentence case (only first letter capitalized, not title
    # case where every word is capitalized).
    for fig in returned_figures:
        title = fig["title"]
        assert title == title[0].upper() + title[1:], (
            f"Title {title!r} is not in sentence case"
        )
        # No word after the first should be capitalized solely due to title()
        words = title.split()
        if len(words) > 1:
            assert not all(w[0].isupper() for w in words[1:] if w), (
                f"Title {title!r} appears to use title case, not sentence case"
            )


def test_get_project_figures_autodetects_dvc_stored(
    client: TestClient,
) -> None:
    """Figures stored with DVC (in dvc_lock_outs) must be auto-detected."""
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        id="00000000-0000-0000-0000-000000000001",
        owner_account_name="test-owner",
        address="test-project",
        name="test-project",
        file_locks=[],
    )
    fake_tree = SimpleNamespace(is_file=lambda path: False)
    fake_repo = SimpleNamespace()
    # Repo has no git-tracked blobs
    fake_commit = SimpleNamespace()
    fake_commit.tree = SimpleNamespace(traverse=lambda: iter([]))
    fake_repo.head = SimpleNamespace(commit=fake_commit)
    # DVC lock outs contain figure files and non-figure files
    dvc_detected_paths = [
        "figures/plot.png",
        "results/figures/result.png",
    ]
    dvc_ignored_paths = [
        "data/output.png",  # not in a figure dir
        "figures/plot.txt",  # unsupported extension
    ]
    dvc_lock_outs = {}
    for p in dvc_detected_paths + dvc_ignored_paths:
        dvc_lock_outs[p] = {"path": p, "md5": "abc123", "type": "file"}
    # Add a dir entry that must be skipped
    dvc_lock_outs["figures"] = {"path": "figures", "type": "dir"}
    fake_contents = ContentsItem(
        name="fig",
        path="fig",
        type="file",
        size=0,
        in_repo=True,
        content=None,
        url=None,
        storage=None,
    )
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=fake_repo,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={},
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_repo_tree_for_ref",
            return_value=fake_tree,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_and_dvc_outs_from_tree",
            return_value=CkInfoAndOuts({}, dvc_lock_outs, {}, {}),
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_contents_from_tree",
            return_value=fake_contents,
        ),
    ):
        response = client.get(
            "/projects/test-owner/test-project/figures?limit=100"
        )
    assert response.status_code == 200
    returned_figures = response.json()["items"]
    returned_paths = {fig["path"] for fig in returned_figures}
    for path in dvc_detected_paths:
        assert path in returned_paths, (
            f"Expected DVC path {path!r} to be detected"
        )
    for path in dvc_ignored_paths:
        assert path not in returned_paths, (
            f"Expected DVC path {path!r} to be ignored"
        )
    # Dir entry must not appear
    assert "figures" not in returned_paths


def test_get_project_figures_dvc_no_duplicates_with_git(
    client: TestClient,
) -> None:
    """A figure tracked in both git tree and DVC lock outs must appear once."""
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        id="00000000-0000-0000-0000-000000000001",
        owner_account_name="test-owner",
        address="test-project",
        name="test-project",
        file_locks=[],
    )
    fake_tree = SimpleNamespace(is_file=lambda path: False)
    shared_path = "figures/shared.png"
    fake_blob = _make_fake_blob(shared_path)
    fake_commit = SimpleNamespace()
    fake_commit.tree = SimpleNamespace(traverse=lambda: iter([fake_blob]))
    fake_repo = SimpleNamespace()
    fake_repo.head = SimpleNamespace(commit=fake_commit)
    # Same path also appears in dvc_lock_outs
    dvc_lock_outs = {
        shared_path: {"path": shared_path, "md5": "abc123", "type": "file"},
    }
    fake_contents = ContentsItem(
        name="fig",
        path="fig",
        type="file",
        size=0,
        in_repo=True,
        content=None,
        url=None,
        storage=None,
    )
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=fake_repo,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={},
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_repo_tree_for_ref",
            return_value=fake_tree,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_and_dvc_outs_from_tree",
            return_value=CkInfoAndOuts({}, dvc_lock_outs, {}, {}),
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_contents_from_tree",
            return_value=fake_contents,
        ),
    ):
        response = client.get(
            "/projects/test-owner/test-project/figures?limit=100"
        )
    assert response.status_code == 200
    returned_figures = response.json()["items"]
    paths = [fig["path"] for fig in returned_figures]
    assert paths.count(shared_path) == 1, (
        f"Expected {shared_path!r} to appear exactly once, got {paths}"
    )


def test_get_project_figures_autodetects_dvc_pointer_files(
    client: TestClient,
) -> None:
    """Figures stored via standalone .dvc pointer files must be auto-detected.

    When a blob ending in '.dvc' is found in the git tree (e.g.
    'figures/plot.png.dvc'), the derived path ('figures/plot.png') should be
    checked and added as a figure if it passes the extension/directory filter.
    """
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        id="00000000-0000-0000-0000-000000000001",
        owner_account_name="test-owner",
        address="test-project",
        name="test-project",
        file_locks=[],
    )
    fake_tree = SimpleNamespace(is_file=lambda path: False)
    fake_repo = SimpleNamespace()
    # Blobs that are .dvc pointer files whose derived paths are figures
    dvc_pointer_detected = [
        "figures/plot.png",
        "results/figures/result.pdf",
    ]
    # .dvc pointer files whose derived paths are NOT figures
    dvc_pointer_ignored = [
        "data/output.png",  # not in a figure dir
        "figures/data.txt",  # unsupported extension
    ]
    # Build fake blobs: use the .dvc pointer file paths
    blobs = [_make_fake_blob(p + ".dvc") for p in dvc_pointer_detected] + [
        _make_fake_blob(p + ".dvc") for p in dvc_pointer_ignored
    ]
    fake_commit = SimpleNamespace()
    fake_commit.tree = SimpleNamespace(traverse=lambda: iter(blobs))
    fake_repo.head = SimpleNamespace(commit=fake_commit)
    fake_contents = ContentsItem(
        name="fig",
        path="fig",
        type="file",
        size=0,
        in_repo=True,
        content=None,
        url=None,
        storage=None,
    )
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=fake_repo,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={},
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_repo_tree_for_ref",
            return_value=fake_tree,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_and_dvc_outs_from_tree",
            return_value=CkInfoAndOuts({}, {}, {}, {}),
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_contents_from_tree",
            return_value=fake_contents,
        ),
    ):
        response = client.get(
            "/projects/test-owner/test-project/figures?limit=100"
        )
    assert response.status_code == 200
    returned_figures = response.json()["items"]
    returned_paths = {fig["path"] for fig in returned_figures}
    for path in dvc_pointer_detected:
        assert path in returned_paths, (
            f"Expected .dvc-pointer-tracked figure {path!r} to be detected"
        )
    for path in dvc_pointer_ignored:
        assert path not in returned_paths, (
            f"Expected .dvc-pointer-tracked non-figure {path!r} to be ignored"
        )
    # The .dvc pointer files themselves must not appear as figures
    for path in dvc_pointer_detected + dvc_pointer_ignored:
        assert path + ".dvc" not in returned_paths, (
            f"Pointer file {path + '.dvc'!r} must not appear as a figure"
        )


def test_get_project_figures_dvc_pointer_no_duplicates_with_dvc_lock(
    client: TestClient,
) -> None:
    """A figure in both dvc_lock_outs and a .dvc pointer blob must appear once.

    If a path is already in dvc_lock_outs (pipeline output), encountering the
    corresponding .dvc blob in the git tree must not produce a duplicate.
    """
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        id="00000000-0000-0000-0000-000000000001",
        owner_account_name="test-owner",
        address="test-project",
        name="test-project",
        file_locks=[],
    )
    fake_tree = SimpleNamespace(is_file=lambda path: False)
    shared_path = "figures/shared.png"
    # Git tree contains a .dvc pointer blob for the same figure
    fake_blob = _make_fake_blob(shared_path + ".dvc")
    fake_commit = SimpleNamespace()
    fake_commit.tree = SimpleNamespace(traverse=lambda: iter([fake_blob]))
    fake_repo = SimpleNamespace()
    fake_repo.head = SimpleNamespace(commit=fake_commit)
    # Same path also appears in dvc_lock_outs (pipeline output)
    dvc_lock_outs = {
        shared_path: {"path": shared_path, "md5": "abc123", "type": "file"},
    }
    fake_contents = ContentsItem(
        name="fig",
        path="fig",
        type="file",
        size=0,
        in_repo=True,
        content=None,
        url=None,
        storage=None,
    )
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=fake_repo,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={},
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_repo_tree_for_ref",
            return_value=fake_tree,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_and_dvc_outs_from_tree",
            return_value=CkInfoAndOuts({}, dvc_lock_outs, {}, {}),
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_contents_from_tree",
            return_value=fake_contents,
        ),
    ):
        response = client.get(
            "/projects/test-owner/test-project/figures?limit=100"
        )
    assert response.status_code == 200
    returned_figures = response.json()["items"]
    returned_paths = [fig["path"] for fig in returned_figures]
    assert returned_paths.count(shared_path) == 1, (
        f"Expected {shared_path!r} to appear exactly once, got {returned_paths}"
    )


def test_get_project_pipeline_reads_at_ref(client: TestClient) -> None:
    """The pipeline endpoint must read files at the requested ref.

    get_repo only fetches a ref; it never checks it out, so reading from
    the working tree would silently return the default branch's pipeline.
    The endpoint must therefore read through get_repo_tree_for_ref.
    """
    fake_project = SimpleNamespace(path=None, former_locations=[])
    fake_repo = SimpleNamespace()

    files = {
        "dvc.yaml": "stages:\n  train:\n    cmd: python train.py\n",
    }

    class FakeTree:
        def is_file(self, path: str) -> bool:
            return path in files

        def read_text(self, path: str, encoding: str = "utf-8") -> str:
            return files[path]

    fake_tree = FakeTree()

    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=fake_repo,
        ) as mock_get_repo,
        patch(
            "app.api.routes.projects.core.app.projects.get_repo_tree_for_ref",
            return_value=fake_tree,
        ) as mock_get_tree,
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={},
        ) as mock_get_ck_info,
    ):
        response = client.get(
            "/projects/test-owner/test-project/pipeline?ref=some-branch"
        )

    assert response.status_code == 200
    body = response.json()
    assert "train" in body["dvc_stages"]
    # The ref must be forwarded to get_repo so the branch is fetched
    assert mock_get_repo.call_args.kwargs["ref"] == "some-branch"
    # ...and to get_repo_tree_for_ref so files are read at that snapshot
    # rather than from the live working-tree checkout
    mock_get_tree.assert_called_once_with(fake_repo, "some-branch", path=None)
    # ...and to the Calkit metadata read for the same reason
    assert mock_get_ck_info.call_args.kwargs["ref"] == "some-branch"


def test_get_project_pipeline_reports_invalid_pipeline(
    client: TestClient,
) -> None:
    fake_project = SimpleNamespace(path=None)
    fake_repo = SimpleNamespace()
    # Two stages writing overlapping outputs: valid YAML, but DVC rejects it
    # when it builds the graph. That's the user's pipeline to fix, so the
    # endpoint has to say so rather than 500.
    files = {
        "dvc.yaml": (
            "stages:\n"
            "  make-dir:\n"
            "    cmd: python a.py\n"
            "    outs:\n"
            "    - results\n"
            "  make-file:\n"
            "    cmd: python b.py\n"
            "    outs:\n"
            "    - results/out.csv\n"
        ),
    }

    class FakeTree:
        def is_file(self, path: str) -> bool:
            return path in files

        def read_text(self, path: str, encoding: str = "utf-8") -> str:
            return files[path]

    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.app.projects.get_repo_tree_for_ref",
            return_value=FakeTree(),
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={},
        ),
    ):
        response = client.get("/projects/test-owner/test-project/pipeline")
    assert response.status_code == 200
    body = response.json()
    # The reason is reported, and names the conflict so it's actionable.
    assert body["error"]
    assert "overlap" in body["error"].lower()
    # No diagram, but the declared stages still come back so the page has
    # something to show alongside the explanation.
    assert body["mermaid"] == ""
    assert set(body["dvc_stages"]) == {"make-dir", "make-file"}


class _EmptyTree:
    """A repo tree with no files (defeats auto-detection in tests)."""

    def traverse(self):
        return []


def _ls_tree(tracked: list[str], *args: str) -> str:
    """List ``tracked`` files like ``git ls-tree`` at ``some-branch``."""
    from git.exc import GitCommandError

    opts = [a for a in args if a.startswith("-")]
    ref, *paths = [a for a in args if not a.startswith("-")]
    if "" in paths:
        raise GitCommandError("ls-tree", 128, "empty string is not valid")
    if ref != "some-branch":
        return ""
    if not paths:
        return "\n".join(f for f in tracked if "-r" in opts or "/" not in f)
    return "\n".join(
        f
        for f in tracked
        for p in paths
        if f == p.rstrip("/") or f.startswith(p.rstrip("/") + "/")
    )


def _get_declared_at_ref(
    client: TestClient,
    endpoint: str,
    ck_key: str,
    declared: list,
    extra: dict | None = None,
    tracked: list[str] | None = None,
    contents: dict[str, str] | None = None,
):
    """GET an artifact listing at a ref with ``declared`` in calkit.yaml,
    along with anything else in ``extra``, and ``tracked`` files in Git,
    with their ``contents``.
    """
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        owner_account_name="o",
        address="p",
        name="p",
        owner_github_name="o",
        git_repo_url="https://github.com/o/p",
    )
    fake_repo = SimpleNamespace(
        working_dir="/tmp/nonexistent",
        commit=lambda _ref: SimpleNamespace(tree=_EmptyTree()),
        head=SimpleNamespace(commit=SimpleNamespace(tree=_EmptyTree())),
        # Listed at the ref, which the test reads at
        git=SimpleNamespace(
            ls_tree=lambda *args: _ls_tree(tracked or [], *args),
            show=lambda spec: (contents or {})[spec.split(":", 1)[1]],
        ),
    )
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=fake_repo,
        ) as mock_get_repo,
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={
                ck_key: [
                    dict(d) if isinstance(d, dict) else d for d in declared
                ]
            }
            | (extra or {}),
        ) as mock_ck_for_ref,
        patch(
            "app.api.routes.projects.core.app.projects"
            ".get_dvc_pipeline_for_ref",
            return_value={},
        ) as mock_pipeline_for_ref,
        patch(
            "app.api.routes.projects.core.app.projects.get_repo_tree_for_ref",
            return_value=object(),
        ),
        patch(
            "app.api.routes.projects.core.app.projects"
            ".get_ck_info_and_dvc_outs_from_tree",
            return_value=CkInfoAndOuts({}, {}, {}, {}),
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_contents_from_tree",
            return_value=ContentsItem(
                name="x",
                path="x",
                type="file",
                size=1,
                in_repo=True,
                content=None,
                url=None,
                storage=None,
                dir_items=None,
            ),
        ),
        patch(
            "app.api.routes.projects.core.calkit.overleaf.get_sync_info",
            return_value={},
        ),
    ):
        response = client.get(
            f"/projects/test-owner/test-project/{endpoint}?ref=some-branch"
        )
    return response, mock_get_repo, mock_ck_for_ref, mock_pipeline_for_ref


def _ref_aware_endpoint_reads_declared_at_ref(
    client: TestClient, endpoint: str, ck_key: str
) -> None:
    """Shared assertions: declared metadata + pipeline read at the ref.

    get_repo only fetches a ref, it does not check it out, so the declared
    publications/presentations list and the DVC pipeline must be read via
    the ref-aware helpers rather than the live working tree.
    """
    (
        response,
        mock_get_repo,
        mock_ck_for_ref,
        mock_pipeline_for_ref,
    ) = _get_declared_at_ref(
        client,
        endpoint,
        ck_key,
        [{"path": f"declared/from-{ck_key}.pdf", "title": "Declared"}],
    )
    assert response.status_code == 200, response.text
    paths = [item["path"] for item in response.json()]
    assert f"declared/from-{ck_key}.pdf" in paths
    assert mock_get_repo.call_args.kwargs["ref"] == "some-branch"
    # Declared metadata and the DVC pipeline must come from the ref, not
    # the working tree
    assert mock_ck_for_ref.call_args.kwargs["ref"] == "some-branch"
    pipeline_args = mock_pipeline_for_ref.call_args
    assert pipeline_args.kwargs.get("ref", pipeline_args.args[1]) == (
        "some-branch"
    )


def test_get_project_publications_reads_declared_at_ref(
    client: TestClient,
) -> None:
    _ref_aware_endpoint_reads_declared_at_ref(
        client, "publications", "publications"
    )


def test_get_project_presentations_reads_declared_at_ref(
    client: TestClient,
) -> None:
    _ref_aware_endpoint_reads_declared_at_ref(
        client, "presentations", "presentations"
    )


def test_get_project_documents(client: TestClient) -> None:
    # Read at the ref, forgiving about hand-written entries
    doc_url = "https://docs.google.com/document/d/abc/edit"
    response, mock_get_repo, mock_ck_for_ref, _ = _get_declared_at_ref(
        client,
        "documents",
        "documents",
        [
            {"path": "drafts/main.tex", "title": "Draft", "description": "D"},
            {"path": "notes/field-notes.md"},
            {"path": "talk.qmd", "kind": "slides", "stage": "build-talk"},
            {"path": "bad.md", "description": 5},
            "not-a-mapping",
            {"title": "No path"},
            {"path": "guide", "title": "Guide"},
            {"path": "docs/some-thing.md", "title": "Some thing"},
            # Declared by what its stage builds, as it'd be exported
            {"path": "built/b.pdf", "title": "Built"},
            # In the MyST project a stage builds
            {"path": "site/index.md", "title": "Site"},
        ],
        extra={
            "pipeline": {
                "stages": {
                    "paper": {
                        "kind": "typst",
                        "target_path": "paper/paper.typ",
                    },
                    "draft": {"kind": "latex", "target_path": "draft/d.tex"},
                    "built": {"kind": "latex", "target_path": "built/b.tex"},
                    "talk": {
                        "kind": "quarto",
                        "wdir": "talks",
                        "target_path": "t.qmd",
                    },
                    "setup": {
                        "kind": "myst",
                        "target_path": "guide/setup.qmd",
                    },
                    "docs": {
                        "kind": "markdown",
                        "target_path": "docs/index.md",
                    },
                    "plot": {
                        "kind": "python-script",
                        "target_path": "plot.py",
                    },
                    "up": {"kind": "latex", "target_path": "../x.tex"},
                    "site": {"kind": "myst", "target_path": "site"},
                }
            },
            "presentations": [{"path": "talks/t.pdf", "kind": "slides"}],
            "syncs": [
                {"kind": "google-docs", "path": p, "url": doc_url}
                for p in [
                    # Listed on its own, not only in its folder
                    "docs/synced.md",
                    # Declared, so not listed again
                    "notes/field-notes.md",
                    # Not at this ref
                    "gone.md",
                ]
            ]
            + ["odd", {"path": "docs/index.md", "url": "https://x.org"}],
        },
        contents={
            "docs/synced.md": "Intro\n\n# In two places\n",
            "paper/paper.typ": '#set document(title: "A \\"Typst\\" paper")\n',
        },
        tracked=[
            "guide/index.md",
            "guide/setup.qmd",
            "guide/logo.png",
            "guide/_build/index.md",
            "docs/index.md",
            "docs/api/core.md",
            "docs/.hidden/x.md",
            "docs/some-thing.md",
            "docs/synced.md",
            "notes/field-notes.md",
            "README.md",
        ],
    )
    assert response.status_code == 200, response.text
    no_files = {
        "files": None,
        "detected": False,
        "source_path": None,
        "stage_kind": None,
        "google_doc_url": None,
    }
    assert response.json() == [
        {
            "path": "drafts/main.tex",
            "title": "Draft",
            "description": "D",
            "stage": None,
        }
        | no_files,
        {
            "path": "notes/field-notes.md",
            "title": "Field notes",
            "description": None,
            "stage": None,
        }
        | no_files
        | {"google_doc_url": doc_url},
        {
            "path": "talk.qmd",
            "title": "Talk",
            "description": None,
            "stage": "build-talk",
        }
        | no_files,
        # A declared folder lists the documents in it
        {
            "path": "guide",
            "title": "Guide",
            "description": None,
            "stage": None,
            "files": ["guide/index.md", "guide/setup.qmd"],
            "detected": False,
            "source_path": None,
            "stage_kind": None,
            "google_doc_url": None,
        },
        {
            "path": "docs/some-thing.md",
            "title": "Some thing",
            "description": None,
            "stage": None,
        }
        | no_files,
        # With its stage and source, which isn't listed again
        {
            "path": "built/b.pdf",
            "title": "Built",
            "description": None,
            "stage": "built",
            "files": None,
            "detected": False,
            "source_path": "built/b.tex",
            "stage_kind": "latex",
            "google_doc_url": None,
        },
        # Itself, with the stage building the folder it's in
        {
            "path": "site/index.md",
            "title": "Site",
            "description": None,
            "stage": "site",
            "files": None,
            "detected": False,
            "source_path": "site/index.md",
            "stage_kind": "myst",
            "google_doc_url": None,
        },
        {
            "path": "docs/synced.md",
            "title": "In two places",
            "description": None,
            "stage": None,
        }
        | no_files
        | {"detected": True, "google_doc_url": doc_url},
        # A document a stage builds, titled as it titles itself, or else by
        # its path, unless it's listed otherwise, e.g., labeled a
        # presentation, in a folder, or not a document
        {
            "path": "paper/paper.typ",
            "title": 'A "Typst" paper',
            "description": None,
            "stage": "paper",
            "files": None,
            "detected": True,
            "source_path": "paper/paper.typ",
            "stage_kind": "typst",
            "google_doc_url": None,
        },
        {
            "path": "draft/d.tex",
            "title": "D",
            "description": None,
            "stage": "draft",
            "files": None,
            "detected": True,
            "source_path": "draft/d.tex",
            "stage_kind": "latex",
            "google_doc_url": None,
        },
        # A docs folder shows without being declared, though a document in
        # it is, without that document, and notes/ has no other documents
        {
            "path": "docs",
            "title": "Docs",
            "description": None,
            "stage": None,
            "files": ["docs/api/core.md", "docs/index.md"],
            "detected": True,
            "source_path": None,
            "stage_kind": None,
            "google_doc_url": None,
        },
        # The README of a project at the repo root
        {
            "path": "README.md",
            "title": "README",
            "description": None,
            "stage": None,
            "files": None,
            "detected": True,
            "source_path": None,
            "stage_kind": None,
            "google_doc_url": None,
        },
    ]
    assert mock_get_repo.call_args.kwargs["ref"] == "some-branch"
    assert mock_ck_for_ref.call_args.kwargs["ref"] == "some-branch"


def test_get_project_publications_tolerates_odd_declarations(
    client: TestClient,
) -> None:
    # calkit.yaml is hand-written, so one odd entry can't 500 the listing. A
    # publication with no title, one whose kind the hub doesn't know, and a
    # list item that isn't a mapping at all all showed up in real projects; a
    # strict model turned any of them into a failed page
    response, _, _, _ = _get_declared_at_ref(
        client,
        "publications",
        "publications",
        [
            {"path": "pubs/joss/paper.md"},
            {"path": "pubs/JFM/my-paper.pdf", "kind": "journal-article"},
            {"path": "pubs/legacy.pdf", "type": "report"},
            {"path": "pubs/thesis.pdf", "kind": "made-up"},
            {"path": "pubs/poster.pdf", "kind": "poster"},
            "not-a-mapping",
            {"title": "No path"},
        ],
    )
    assert response.status_code == 200, response.text
    pubs = {pub["path"]: pub for pub in response.json()}
    # A missing title falls back to the file name
    assert pubs["pubs/joss/paper.md"]["title"] == "Paper"
    assert pubs["pubs/joss/paper.md"]["kind"] is None
    assert pubs["pubs/JFM/my-paper.pdf"]["kind"] == "journal-article"
    assert pubs["pubs/JFM/my-paper.pdf"]["title"] == "My paper"
    # The hub wrote `type` before this was renamed to `kind`
    assert pubs["pubs/legacy.pdf"]["kind"] == "report"
    # An unrecognized kind is dropped rather than refused, as is one that
    # belongs to a different artifact: posters are presentations
    assert pubs["pubs/thesis.pdf"]["kind"] is None
    assert pubs["pubs/poster.pdf"]["kind"] is None
    # Entries that name no file are skipped rather than raising
    assert len(pubs) == 5


def test_get_project_presentations_tolerates_odd_declarations(
    client: TestClient,
) -> None:
    # Presentations read the same hand-written declarations
    response, _, _, _ = _get_declared_at_ref(
        client,
        "presentations",
        "presentations",
        [
            {"path": "slides/talk.pdf"},
            {"path": "slides/legacy.pdf", "type": "slides"},
            {"path": "slides/odd.pdf", "kind": "talk"},
        ],
    )
    assert response.status_code == 200, response.text
    pres = {p["path"]: p for p in response.json()}
    assert pres["slides/talk.pdf"]["title"] == "Talk"
    assert pres["slides/legacy.pdf"]["kind"] == "slides"
    # "talk" was a hub-only kind the CLI refuses, so it's no longer one here
    assert pres["slides/odd.pdf"]["kind"] is None


def test_google_slides_presentations(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    tmp_path,
) -> None:
    import calkit.google as gs

    pid = "1AbCdEfGhIjKlMnOpQrStUv"
    url = gs.get_file_url("presentation", pid)
    # A presentation exported from Google Slides says where it's edited,
    # its stage found from the pipeline's outputs, and what it shows
    shown = [{"kind": "value", "path": "results/wake.json", "key": "u"}]
    with patch(
        "app.api.routes.projects.core._get_google_slides_components",
        return_value=shown,
    ):
        response, _, _, _ = _get_declared_at_ref(
            client,
            "presentations",
            "presentations",
            [
                {"path": "poster.pdf"},
                {"path": "slides/talk.pdf"},
            ],
            extra={
                "pipeline": {
                    "stages": {
                        "export-poster": {
                            "kind": "google-slides-export",
                            "url": url,
                            "outputs": ["poster.pdf"],
                        }
                    }
                }
            },
        )
    assert response.status_code == 200, response.text
    pres = {p["path"]: p for p in response.json()}
    assert pres["poster.pdf"]["stage"] == "export-poster"
    assert pres["poster.pdf"]["edit_url"] == url
    assert pres["poster.pdf"]["components"] == [
        {
            "kind": "value",
            "path": "results/wake.json",
            "key": "u",
            "format": None,
            "slide_id": None,
        }
    ]
    assert pres["slides/talk.pdf"]["components"] == []
    assert pres["slides/talk.pdf"]["edit_url"] is None
    # Creating one adds it and its stage to the project, and commits
    repo = git.Repo.init(tmp_path)
    ryaml.dump(
        {"presentations": [{"path": "taken.pdf"}]}, tmp_path / "calkit.yaml"
    )
    repo.git.add("calkit.yaml")
    repo.git.commit(["-m", "Init"])
    created = []
    linked = []

    class Client:
        def create_presentation(self, title):
            created.append(title)
            return {
                "id": pid,
                "title": title,
                "kind": "presentation",
                "url": url,
                "modified_time": "2026-11-09T00:00:00.000Z",
            }

    def post(path):
        with (
            patch(
                "app.api.routes.projects.core.app.projects.get_project",
                return_value=SimpleNamespace(path=None),
            ),
            patch("app.api.routes.projects.core.get_repo", return_value=repo),
            patch(
                "app.api.routes.projects.core.push_and_expire"
            ) as push_and_expire,
            patch(
                "app.api.routes.projects.core.users.get_google_client",
                return_value=Client(),
            ),
            patch(
                "app.api.routes.projects.core.app.projects."
                "link_project_google_file"
            ) as link,
        ):
            r = client.post(
                "/projects/o/p/presentations/google-slides",
                headers=normal_user_token_headers,
                json={"title": "My poster", "path": path, "kind": "poster"},
            )
        linked.extend(c.kwargs["file_id"] for c in link.call_args_list)
        return r, push_and_expire

    r, push_and_expire = post("poster/poster.pdf")
    assert r.status_code == 200, r.text
    assert r.json()["stage"] == "export-poster"
    assert r.json()["edit_url"] == url
    push_and_expire.assert_called_once()
    with open(tmp_path / "calkit.yaml") as f:
        ck_info = ryaml.load(f)
    assert ck_info["presentations"][-1] == {
        "path": "poster/poster.pdf",
        "title": "My poster",
        "kind": "poster",
    }
    assert ck_info["pipeline"]["stages"]["export-poster"]["url"] == url
    assert (tmp_path / gs.get_edit_time_path(pid)).is_file()
    assert (
        repo.head.commit.message.strip()
        == "Add presentation poster/poster.pdf"
    )
    # What it shows is read from what its export recorded, if anything
    from app.api.routes.projects.core import _get_google_slides_components

    assert _get_google_slides_components(repo, None, url) == []
    components_path = tmp_path / gs.get_components_path(pid)
    components_path.write_text(json.dumps(shown))
    repo.git.add(str(components_path))
    repo.git.commit(["-m", "Export"])
    assert _get_google_slides_components(repo, None, url) == shown
    assert not repo.is_dirty(untracked_files=True)
    # Whatever else the file holds is left out, e.g., after a bad merge
    for content, expected in [
        (shown + [{"kind": "image", "path": None}, "x"], shown),
        ({"kind": "figure"}, []),
    ]:
        components_path.write_text(json.dumps(content))
        repo.git.add(str(components_path))
        repo.git.commit(["-m", "Export"])
        assert _get_google_slides_components(repo, None, url) == expected
    components_path.write_text(json.dumps(shown))
    repo.git.add(str(components_path))
    repo.git.commit(["-m", "Export"])
    # It's linked to the project, so collaborators reach it
    assert linked == [pid]
    # One that can't be added is refused before it's created in Drive
    for path in ["taken.pdf", "poster/poster.png"]:
        r, _ = post(path)
        assert r.status_code == 422, r.text
    assert created == ["My poster"]
    assert linked == [pid]


def test_google_file_projects(
    client: TestClient,
    normal_user_token_headers: dict[str, str],
    tmp_path,
) -> None:
    import calkit.google as gs

    file_id = "1AbCdEfGhIjKlMnOpQrStUv"
    url = gs.get_file_url("drawing", file_id)
    repo = git.Repo.init(tmp_path)
    ryaml.dump({"figures": [{"path": "taken.png"}]}, tmp_path / "calkit.yaml")
    repo.git.add("calkit.yaml")
    repo.git.commit(["-m", "Init"])
    project = SimpleNamespace(
        path=None, owner_account_name="o", address="p", title="My project"
    )
    linked: list[str] = []

    class Client:
        def get_file_info(self, file_id):
            return {
                "id": file_id,
                "title": "Setup diagram",
                "kind": "drawing",
                "url": url,
                "modified_time": "2026-11-09T00:00:00.000Z",
            }

    def get(projects):
        with (
            patch(
                "app.api.routes.projects.core.app.projects."
                "get_google_file_projects",
                return_value=projects,
            ),
            patch("app.api.routes.projects.core.get_repo", return_value=repo),
        ):
            return client.get(
                f"/user/google/files/{file_id}/projects",
                headers=normal_user_token_headers,
            )

    def post(outputs):
        with (
            patch(
                "app.api.routes.projects.core.app.projects.get_project",
                return_value=project,
            ),
            patch("app.api.routes.projects.core.get_repo", return_value=repo),
            patch(
                "app.api.routes.projects.core.push_and_expire"
            ) as push_and_expire,
            patch(
                "app.api.routes.projects.core.users.get_google_client",
                return_value=Client(),
            ),
            patch(
                "app.api.routes.projects.core.app.projects."
                "link_project_google_file"
            ) as link,
        ):
            r = client.post(
                f"/projects/o/p/google/files/{file_id}/stages",
                headers=normal_user_token_headers,
                json={"outputs": outputs},
            )
        linked.extend(c.kwargs["file_id"] for c in link.call_args_list)
        return r, push_and_expire

    # A file in no project
    r = get([])
    assert r.status_code == 200, r.text
    assert r.json() == []
    # A linked file no stage exports yet
    r = get([project])
    assert r.status_code == 200, r.text
    assert r.json() == [
        {
            "owner_name": "o",
            "project_name": "p",
            "title": "My project",
            "stages": [],
            "recorded_modified_time": None,
            "components": [],
        }
    ]
    # Adding it makes its stage and figure, commits, and links it
    r, push_and_expire = post(["figures/setup.png", "figures/setup.pdf"])
    assert r.status_code == 200, r.text
    stage = {
        "name": "export-setup",
        "kind": "google-drawings-export",
        "outputs": ["figures/setup.png", "figures/setup.pdf"],
        "frozen": False,
    }
    assert r.json() == stage
    push_and_expire.assert_called_once()
    assert linked == [file_id]
    assert repo.head.commit.message.strip() == (
        "Add figures/setup.png from Google Drawings"
    )
    assert not repo.is_dirty(untracked_files=True)
    with open(tmp_path / "calkit.yaml") as f:
        ck_info = ryaml.load(f)
    assert ck_info["pipeline"]["stages"]["export-setup"]["url"] == url
    assert {"path": "figures/setup.png", "title": "Setup diagram"} in ck_info[
        "figures"
    ]
    # Then the lookup says what exports it and the edit it last saw
    r = get([project])
    assert r.status_code == 200, r.text
    assert r.json()[0]["stages"] == [stage]
    assert r.json()[0]["recorded_modified_time"] == "2026-11-09T00:00:00.000Z"
    # A frozen stage says so, and another file's stage is left out
    ck_info["pipeline"]["stages"]["export-setup"]["frozen"] = True
    ck_info["pipeline"]["stages"]["export-other"] = {
        "kind": "google-drawings-export",
        "url": gs.get_file_url("drawing", "2" + file_id[1:]),
        "outputs": ["figures/other.png"],
    }
    ryaml.dump(ck_info, tmp_path / "calkit.yaml")
    repo.git.commit(["-am", "Freeze"])
    r = get([project])
    assert r.json()[0]["stages"] == [stage | {"frozen": True}]
    # A figure a document shows from the file counts too
    ck_info["pipeline"]["stages"]["tutorial"] = {
        "kind": "markdown",
        "target_path": "docs/tutorial.md",
    }
    ryaml.dump(ck_info, tmp_path / "calkit.yaml")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "tutorial.md").write_text(
        f"<!-- calkit google-drawings-export {url} -->\n\n"
        "![Setup](img/setup.png)\n"
    )
    repo.git.add(["calkit.yaml", "docs/tutorial.md"])
    repo.git.commit(["-m", "Add tutorial"])
    r = get([project])
    assert r.json()[0]["stages"] == [
        stage | {"frozen": True},
        {
            "name": "tutorial/setup",
            "kind": "google-drawings-export",
            "outputs": ["docs/img/setup.png"],
            "frozen": False,
        },
    ]
    # One that can't be added is refused, e.g., a path something else makes
    # or a format the app can't export
    for outputs in [["figures/setup.png"], ["figures/new.docx"], []]:
        r, push_and_expire = post(outputs)
        assert r.status_code == 422, r.text
        push_and_expire.assert_not_called()
    assert linked == [file_id]


def test_project_google_presentations(client: TestClient, db: Session) -> None:
    import calkit.google as gs

    def create_verified_user():
        # Only a verified email is shared files
        user = create_random_user(db)
        user.email_verified_at = datetime.now(timezone.utc)
        db.add(user)
        db.commit()
        return user

    project, owner_headers = _make_owner_with_project(db, client)
    owner = project.owner_account.user
    owner.email_verified_at = datetime.now(timezone.utc)
    db.add(owner)
    db.commit()
    base = f"/projects/{project.owner_account.name}/{project.name}"
    pid = "1AbCdEfGhIjKlMnOpQrStUv"
    collab = create_verified_user()
    collab_headers = authentication_token_from_email(
        client=client, email=collab.email, db=db
    )
    r = client.post(
        f"{base}/collaborators/by-email",
        headers=owner_headers,
        json={"email": collab.email},
    )
    assert r.status_code == 200, r.text

    class FakeClient:
        def __init__(self):
            self.calls = []

        def get_file_info(self, file_id):
            self.calls.append(("info", file_id))
            return {
                "id": file_id,
                "title": "Poster",
                "kind": "presentation",
                "url": gs.get_file_url("presentation", file_id),
                "modified_time": "t1",
            }

        def export_file(self, file_id, mime_type):
            self.calls.append(("export", file_id))
            return b"%PDF"

        def get_comments(self, file_id):
            return [
                {
                    "id": "c",
                    "author": "Ian",
                    "created": "t0",
                    "text": "Why?",
                    "resolved": False,
                    "assignee": None,
                    "replies": [
                        {"author": "Pete", "created": "t1", "text": "OK"}
                    ],
                }
            ]

        def get_document(self, file_id):
            return {"revision_id": "r1", "n_tabs": 1, "body": {}}

        def edit_document(self, file_id, requests, revision_id, image_urls):
            return self.get_file_info(file_id)

        def get_slides(self, file_id):
            return {"page_size": [720.0, 405.0], "slides": []}

        def tag_slides(self, file_id, tags):
            self.calls.append(("tags", file_id))
            return len(tags)

        def get_permission(self, file_id, email=None):
            return drive.setdefault(file_id, {}).get(email or "anyone")

        def share_file(self, file_id, email=None, role="writer"):
            self.calls.append(("share", file_id, email))
            if email is None:
                drive.setdefault(file_id, {})["anyone"] = {
                    "id": "anyoneWithLink",
                    "role": "reader",
                }
                return "anyoneWithLink"
            drive.setdefault(file_id, {})[email] = {
                "id": f"perm-{email}",
                "role": role,
            }
            return f"perm-{email}"

        def set_permission_role(self, file_id, permission_id, role):
            self.calls.append(("role", file_id, permission_id, role))
            for p in drive[file_id].values():
                if p["id"] == permission_id:
                    p["role"] = role

        def unshare_file(self, file_id, permission_id="anyoneWithLink"):
            if permission_id == "anyoneWithLink":
                self.calls.append(("unshare", file_id))
            else:
                self.calls.append(("revoke", file_id, permission_id))
            drive[file_id] = {
                k: p
                for k, p in drive.get(file_id, {}).items()
                if p["id"] != permission_id
            }

    # Who each file is shared with in Google Drive, by email, or "anyone"
    drive: dict[str, dict[str, dict]] = {}
    # Only the owner has connected Google so far
    clients = {owner.id: FakeClient()}

    def get_client(session, user):
        if user.id not in clients:
            raise HTTPException(403, gs.CONNECT_ADVICE)
        return clients[user.id]

    with patch("app.users.get_google_client", side_effect=get_client):
        # Linking it records whose Google account reaches it, and shares it
        # with the project's collaborators in Google, without emailing them
        r = client.post(f"{base}/google/files/{pid}", headers=owner_headers)
        assert r.status_code == 200, r.text
        link = db.get(ProjectGoogleFile, (project.id, pid))
        assert link is not None and link.user_id == owner.id
        assert ("share", pid, collab.email) in clients[owner.id].calls
        assert ("share", pid, owner.email) not in clients[owner.id].calls
        # A collaborator without Google connected reaches it through the
        # owner's
        r = client.get(f"{base}/google/files/{pid}", headers=collab_headers)
        assert r.status_code == 200, r.text
        assert r.json()["modified_time"] == "t1"
        r = client.get(
            f"{base}/google/files/{pid}/export",
            headers=collab_headers,
            params={"format": "pdf"},
        )
        assert r.status_code == 200, r.text
        assert r.content == b"%PDF"
        # Including to edit a document, which only reading a public project
        # isn't enough for
        reader = create_verified_user()
        reader_headers = authentication_token_from_email(
            client=client, email=reader.email, db=db
        )
        was_public = project.is_public
        project.is_public = True
        db.add(project)
        db.commit()
        for headers, status_code in [
            (collab_headers, 200),
            (reader_headers, 403),
        ]:
            for path in (pid, f"{pid}/comments"):
                r = client.get(f"{base}/google/docs/{path}", headers=headers)
                assert r.status_code == status_code, r.text
            r = client.post(
                f"{base}/google/docs/{pid}/edits",
                headers=headers,
                json={"requests": [], "revision_id": "r1"},
            )
            assert r.status_code == status_code, r.text
        project.is_public = was_public
        db.add(project)
        db.commit()
        # A presentation nobody linked is reached through their own, which
        # they need to connect
        r = client.get(f"{base}/google/files/other", headers=collab_headers)
        assert r.status_code == 403
        assert "Connect Google Drive" in r.json()["detail"]
        # Someone without access to the project can't reach it at all
        other = create_verified_user()
        other_headers = authentication_token_from_email(
            client=client, email=other.email, db=db
        )
        r = client.get(f"{base}/google/files/{pid}", headers=other_headers)
        assert r.status_code == 403
        # A collaborator added later is shared it too
        r = client.post(
            f"{base}/collaborators/by-email",
            headers=owner_headers,
            json={"email": other.email},
        )
        assert r.status_code == 200, r.text
        assert ("share", pid, other.email) in clients[owner.id].calls
        # Making the project public lets anyone with the link view it only
        # when asked to, and making it private again stops only that
        with (
            patch(
                "app.api.routes.projects.core.users.get_github_token",
                return_value="token",
            ),
            patch(
                "app.api.routes.projects.core.requests.patch",
                return_value=SimpleNamespace(status_code=200, text=""),
            ),
        ):
            for req in [
                {"is_public": True},
                {"is_public": False},
                {"is_public": True, "share_google_files": True},
                {"is_public": False},
            ]:
                r = client.patch(base, headers=owner_headers, json=req)
                assert r.status_code == 200, r.text
        visibility = [
            c
            for c in clients[owner.id].calls
            if c in [("share", pid, None)] or c[0] == "unshare"
        ]
        assert visibility == [("share", pid, None), ("unshare", pid)]
        # While it's public, anyone can see when it was edited, but only the
        # project's users can export it, since that shows its speaker notes
        with (
            patch(
                "app.api.routes.projects.core.users.get_github_token",
                return_value="token",
            ),
            patch(
                "app.api.routes.projects.core.requests.patch",
                return_value=SimpleNamespace(status_code=200, text=""),
            ),
        ):
            r = client.patch(
                base, headers=owner_headers, json={"is_public": True}
            )
            assert r.status_code == 200, r.text
            outsider = create_random_user(db)
            outsider_headers = authentication_token_from_email(
                client=client, email=outsider.email, db=db
            )
            for headers in [{}, outsider_headers]:
                r = client.get(f"{base}/google/files/{pid}", headers=headers)
                assert r.status_code == 200, r.text
                r = client.get(
                    f"{base}/google/files/{pid}/export",
                    headers=headers,
                    params={"format": "pptx"},
                )
                assert r.status_code == 403
                r = client.get(
                    f"{base}/google/files/{pid}/slides", headers=headers
                )
                assert r.status_code == 403
                r = client.post(
                    f"{base}/google/files/{pid}/slide-tags",
                    headers=headers,
                    json={"tags": {"f.png": "p"}},
                )
                assert r.status_code in (401, 403, 404)
            r = client.get(
                f"{base}/google/files/{pid}/export",
                headers=collab_headers,
                params={"format": "pptx"},
            )
            assert r.status_code == 200
            r = client.get(
                f"{base}/google/files/{pid}/slides", headers=collab_headers
            )
            assert r.status_code == 200, r.text
            r = client.post(
                f"{base}/google/files/{pid}/slide-tags",
                headers=collab_headers,
                json={"tags": {"f.png": "p"}},
            )
            assert r.json() == {"tagged": 1}
            r = client.patch(
                base, headers=owner_headers, json={"is_public": False}
            )
            assert r.status_code == 200, r.text
            # If Google refuses to stop sharing it, making the project
            # private still does, but says which files are still public
            r = client.patch(
                base,
                headers=owner_headers,
                json={"is_public": True, "share_google_files": True},
            )
            assert r.status_code == 200, r.text

            def refuse(file_id, permission_id="anyoneWithLink"):
                raise gs.GoogleError("Forbidden", 403)

            clients[owner.id].unshare_file = refuse
            r = client.patch(
                base, headers=owner_headers, json={"is_public": False}
            )
            assert r.status_code == 502
            assert f"https://drive.google.com/file/d/{pid}" in r.text
            assert "Restricted" in r.text
            db.expire_all()
            assert not db.get(Project, project.id).is_public
        # A subproject in the same repo has the project's users, but a
        # submodule's are its own
        nested = Project(
            subproject_name="notes",
            title="Notes",
            git_repo_url=project.git_repo_url,
            path="notes",
            owner_account_id=project.owner_account_id,
            superproject_id=project.id,
        )
        submodule = Project(
            subproject_name="solver",
            title="Solver",
            git_repo_url=project.git_repo_url + "-solver",
            owner_account_id=project.owner_account_id,
            superproject_id=project.id,
        )
        db.add_all([nested, submodule])
        db.commit()
        nested_users = projects_module.get_project_user_levels(db, nested)
        assert {u.id for u, _ in nested_users} >= {owner.id, collab.id}
        submodule_users = projects_module.get_project_user_levels(
            db, submodule
        )
        assert collab.id not in {u.id for u, _ in submodule_users}
        # So a subproject's files are shared with the project's users
        db.add(
            ProjectGoogleFile(
                project_id=nested.id, file_id="nestedfile", user_id=owner.id
            )
        )
        db.commit()
        projects_module.share_project_google_files(
            db, project, user_ids=[collab.id]
        )
        assert drive["nestedfile"][collab.email]["role"] == "writer"
        # If the owner disconnects Google, the project can't reach it until
        # someone links it with theirs
        del clients[owner.id]
        r = client.get(f"{base}/google/files/{pid}", headers=collab_headers)
        assert r.status_code == 403
        assert "whoever linked it" in r.json()["detail"]
        clients[collab.id] = FakeClient()
        r = client.post(f"{base}/google/files/{pid}", headers=collab_headers)
        assert r.status_code == 200, r.text
        db.expire_all()
        link = db.get(ProjectGoogleFile, (project.id, pid))
        assert link is not None and link.user_id == collab.id
        r = client.get(f"{base}/google/files/{pid}", headers=other_headers)
        assert r.status_code == 200, r.text
        # Removing a collaborator takes back the access Calkit gave them,
        # unless another project still gives it, but not access they
        # already had
        clients[owner.id] = FakeClient()
        project2 = Project(
            name=f"{project.name}-2",
            title="Second",
            git_repo_url=f"{project.git_repo_url}-2",
            owner_account_id=project.owner_account_id,
        )
        db.add(project2)
        db.commit()
        base2 = f"/projects/{project.owner_account.name}/{project2.name}"
        r = client.post(
            f"{base2}/collaborators/by-email",
            headers=owner_headers,
            json={"email": other.email},
        )
        assert r.status_code == 200, r.text
        r = client.post(f"{base2}/google/files/{pid}", headers=owner_headers)
        assert r.status_code == 200, r.text
        assert ("share", pid, other.email) not in clients[owner.id].calls
        had_it = create_verified_user()
        drive[pid][had_it.email] = {"id": "perm-own", "role": "writer"}
        for user in [had_it, collab]:
            r = client.post(
                f"{base}/collaborators/by-email",
                headers=owner_headers,
                json={"email": user.email},
            )
            assert r.status_code == 200, r.text
        assert ("share", pid, had_it.email) not in clients[collab.id].calls
        db.expire_all()
        grants = {
            (g.project_id, g.user_id): g.permission_id
            for g in db.exec(
                select(ProjectGoogleFileGrant).where(
                    ProjectGoogleFileGrant.file_id == pid
                )
            ).all()
        }
        assert grants[(project.id, other.id)] == f"perm-{other.email}"
        assert grants[(project2.id, other.id)] == f"perm-{other.email}"
        assert (project.id, had_it.id) not in grants
        for b, user in [(base, other), (base, had_it)]:
            r = client.delete(
                f"{b}/collaborators/by-user/{user.id}", headers=owner_headers
            )
            assert r.status_code == 200, r.text
        assert drive[pid][other.email]["id"] == f"perm-{other.email}"
        assert drive[pid][had_it.email]["id"] == "perm-own"
        r = client.delete(
            f"{base2}/collaborators/by-user/{other.id}", headers=owner_headers
        )
        assert r.status_code == 200, r.text
        assert ("revoke", pid, f"perm-{other.email}") in clients[
            owner.id
        ].calls
        assert other.email not in drive[pid]
        db.expire_all()
        assert (
            db.exec(
                select(ProjectGoogleFileGrant).where(
                    ProjectGoogleFileGrant.user_id == other.id
                )
            ).all()
            == []
        )
        # If Google refuses, they're still removed, but told what's left
        third = create_verified_user()
        r = client.post(
            f"{base}/collaborators/by-email",
            headers=owner_headers,
            json={"email": third.email},
        )
        assert r.status_code == 200, r.text
        clients[collab.id].unshare_file = refuse
        r = client.delete(
            f"{base}/collaborators/by-user/{third.id}", headers=owner_headers
        )
        assert r.status_code == 502
        assert f"https://drive.google.com/file/d/{pid}" in r.text
        assert third.email in r.text
        # A grant it couldn't take back is kept, to try again
        db.expire_all()
        assert db.get(ProjectGoogleFileGrant, (project.id, pid, third.id))
        del clients[collab.id].unshare_file
        # Someone who can only read is shared it to read, and to edit once
        # they can
        reader = create_verified_user()
        db.add(
            UserProjectAccess(
                user_id=reader.id, project_id=project.id, role_id=0
            )
        )
        db.commit()
        projects_module.share_project_google_files(
            db, project, user_ids=[reader.id]
        )
        assert drive[pid][reader.email]["role"] == "reader"
        access = db.get(UserProjectAccess, (reader.id, project.id))
        access.role_id = 1
        db.add(access)
        db.commit()
        projects_module.share_project_google_files(
            db, project, user_ids=[reader.id]
        )
        assert drive[pid][reader.email]["role"] == "writer"
        # And only to read again once they can no longer write
        access.role_id = 0
        db.add(access)
        db.commit()
        projects_module.share_project_google_files(
            db, project, user_ids=[reader.id]
        )
        assert drive[pid][reader.email]["role"] == "reader"
        # When whoever linked a file leaves, the project stops reaching it
        # through their Google account, and takes back what it shared
        # through it
        r = client.delete(
            f"{base}/collaborators/by-user/{collab.id}", headers=owner_headers
        )
        assert r.status_code == 200, r.text
        db.expire_all()
        assert db.get(ProjectGoogleFile, (project.id, pid)) is None
        assert set(drive[pid]) == {had_it.email}
        # Deleting a project takes back what it shared, and a file that was
        # public before stays public
        drive[pid]["anyone"] = {"id": "anyoneWithLink", "role": "reader"}
        fourth = create_verified_user()
        r = client.post(
            f"{base2}/collaborators/by-email",
            headers=owner_headers,
            json={"email": fourth.email},
        )
        assert r.status_code == 200, r.text
        assert drive[pid][fourth.email]["role"] == "writer"
        with (
            patch(
                "app.api.routes.projects.core.users.get_github_token",
                return_value="token",
            ),
            patch(
                "app.api.routes.projects.core.requests.patch",
                return_value=SimpleNamespace(status_code=200, text=""),
            ),
        ):
            for req in [
                {"is_public": True, "share_google_files": True},
                {"is_public": False},
            ]:
                r = client.patch(base2, headers=owner_headers, json=req)
                assert r.status_code == 200, r.text
        assert "anyone" in drive[pid]
        r = client.delete(base2, headers=owner_headers)
        assert r.status_code == 200, r.text
        assert fourth.email not in drive[pid]
        assert "anyone" in drive[pid]


def _make_owner_with_project(
    db: Session, client: TestClient
) -> tuple[Project, dict[str, str]]:
    """Create a project owner (with GitHub) + a private project, return the
    project and the owner's auth headers.
    """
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
    db.commit()
    db.refresh(project)
    headers = authentication_token_from_email(
        client=client, email=owner.email, db=db
    )
    return project, headers


def test_get_project_results_autodetects_and_reads_ref(
    client: TestClient,
) -> None:
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        id="00000000-0000-0000-0000-000000000002",
        owner_account_name="test-owner",
        address="test-project",
        name="test-project",
    )
    # Object-like files under a results-style directory, or named results.*
    detected_paths = [
        "results/summary.json",
        "results/deep/nested/out.yaml",
        "result/single.toml",
        "results.json",
    ]
    ignored_paths = [
        "data/output.json",  # parent dir not a results dir
        "summary.json",  # no results directory and not named results.*
        ".results/hidden.json",  # hidden directory
        "results/plot.png",  # not a result extension
        "results/data.csv",  # rows are a table, not a result
        "results/runs.parquet",
    ]
    blobs = [_make_fake_blob(p) for p in detected_paths + ignored_paths]
    fake_commit = SimpleNamespace(
        tree=SimpleNamespace(traverse=lambda: iter(blobs))
    )
    fake_repo = SimpleNamespace(
        commit=lambda _ref: fake_commit,
        head=SimpleNamespace(commit=fake_commit),
    )
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=fake_repo,
        ) as mock_get_repo,
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={
                "results": [
                    # A declared result whose name is the key it is stored
                    # under, not something written to be read
                    {"path": "results/stats.json", "name": "r_squared"},
                    # A declared result with neither, so the path is tidied
                    {"path": "results/mean-velocity.json"},
                    # A title someone wrote is left exactly as it is
                    {"path": "results/rmse.json", "title": "RMSE by run"},
                ]
            },
        ) as mock_ck_for_ref,
        patch(
            "app.api.routes.projects.core.app.projects.get_repo_tree_for_ref",
            return_value=object(),
        ),
        patch(
            "app.api.routes.projects.core.app.projects"
            ".get_ck_info_and_dvc_outs_from_tree",
            return_value=CkInfoAndOuts({}, {}, {}, {}),
        ),
        # The stage that writes a result, and whether it's out of date
        patch(
            "app.api.routes.projects.core.pipeline_at_ref",
            return_value=PipelineAtRef(
                dvc_yaml={},
                dvc_lock={
                    "stages": {
                        "summarize": {
                            "outs": [{"path": "results/summary.json"}]
                        }
                    }
                },
                statuses={"summarize": PipelineStageStatus(status="stale")},
                frozen=set(),
            ),
        ),
    ):
        response = client.get(
            "/projects/test-owner/test-project/results?ref=some-branch"
        )
    assert response.status_code == 200, response.text
    body = response.json()
    paths = [res["path"] for res in body]
    # Declared ones lead, in the order they're declared
    assert paths[:3] == [
        "results/stats.json",
        "results/mean-velocity.json",
        "results/rmse.json",
    ]
    for path in detected_paths:
        assert path in paths, f"Expected {path!r} to be detected"
    for path in ignored_paths:
        assert path not in paths, f"Expected {path!r} to be ignored"
    titles = {res["path"]: res["title"] for res in body}
    # A derived title reads as a title, whether it came from the name or
    # the path; one the user wrote is never rewritten
    assert titles["results/stats.json"] == "R squared"
    assert titles["results/mean-velocity.json"] == "Mean velocity"
    assert titles["results/rmse.json"] == "RMSE by run"
    assert titles["results/deep/nested/out.yaml"] == "Out"
    assert mock_get_repo.call_args.kwargs["ref"] == "some-branch"
    assert mock_ck_for_ref.call_args.kwargs["ref"] == "some-branch"
    by_path = {res["path"]: res for res in body}
    assert by_path["results/summary.json"]["stage"] == "summarize"
    assert by_path["results/summary.json"]["stage_status"]["status"] == "stale"
    assert by_path["results/rmse.json"]["stage_status"] is None


def test_get_project_questions_without_an_index(
    client: TestClient, db: Session
) -> None:
    # Reading questions doesn't write the cross-project index, and doesn't
    # depend on it either: the warm job rebuilds it after a push, so it can
    # be empty or behind while the page still shows every question.
    project, headers = _make_owner_with_project(db, client)
    base = f"/projects/{project.owner_account.name}/{project.name}"
    ck_info = {
        "questions": [
            "Does it work?",
            {"question": "How well?", "hypothesis": "Very"},
            "And for how long?",
        ]
    }
    fake_repo = _make_fake_repo("/tmp/does-not-matter")
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value=ck_info,
        ),
    ):
        r = client.get(f"{base}/questions", headers=headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert [q["question"] for q in body] == [
        "Does it work?",
        "How well?",
        "And for how long?",
    ]
    assert [q["number"] for q in body] == [1, 2, 3]
    assert body[1]["hypothesis"] == "Very"
    # Nothing was indexed by the read
    db.refresh(project)
    assert list(project.questions) == []
    # Ids are stable across reads, so a client keying a list on them isn't
    # re-rendering every question on every poll
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value=ck_info,
        ),
    ):
        again = client.get(f"{base}/questions", headers=headers).json()
    assert [q["id"] for q in again] == [q["id"] for q in body]
    # Once the index catches up, the real row ids are what come back
    app.index.index_questions(session=db, project=project, ck_info=ck_info)
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value=ck_info,
        ),
    ):
        indexed = client.get(f"{base}/questions", headers=headers).json()
    by_number = {q.number: str(q.id) for q in project.questions}
    assert [q["id"] for q in indexed] == [by_number[n] for n in (1, 2, 3)]


def test_get_project_questions_checks_sign_offs(
    client: TestClient, db: Session, tmp_path
) -> None:
    import git

    project, headers = _make_owner_with_project(db, client)
    base = f"/projects/{project.owner_account.name}/{project.name}"
    repo = git.Repo.init(tmp_path)
    with repo.config_writer() as config:
        config.set_value("user", "name", "t")
        config.set_value("user", "email", "t@t")
    ada = {"name": "Ada", "email": "ada@example.org"}
    question = {
        "question": "Does it work?",
        "approach": "Run it.",
        "answer": "Yes.",
        "verifications": [
            {"by": ada, "date": "2026-10-04", "notes": "Read run.py."}
        ],
        "validations": [
            {"by": {**ada, "with_ai": "Claude Opus 5"}, "date": "2026-10-04"}
        ],
    }

    def commit(message: str) -> str:
        with open(tmp_path / "calkit.yaml", "w") as f:
            ryaml.dump({"questions": [question]}, f)
        repo.git.add("calkit.yaml")
        repo.git.commit("-m", message)
        return repo.head.commit.hexsha

    signed = commit("Sign off")
    question["answer"] = "Mostly."
    commit("Edit the answer")
    with patch("app.api.routes.projects.core.get_repo", return_value=repo):
        r = client.get(f"{base}/questions", headers=headers)
        assert r.status_code == 200, r.text
        now = r.json()[0]
        r = client.get(
            f"{base}/questions", params={"ref": signed}, headers=headers
        )
        assert r.status_code == 200, r.text
        then = r.json()[0]
    # Editing the answer makes the validation stale, but not the
    # verification, since the approach and stages didn't change
    assert now["approach"] == "Run it."
    assert [s["status"] for s in now["verifications"]] == ["current"]
    assert now["verifications"][0]["by"] == "Ada"
    assert now["verifications"][0]["notes"] == "Read run.py."
    assert [s["status"] for s in now["validations"]] == ["stale"]
    assert "question was edited" in now["validations"][0]["message"]
    assert now["validations"][0]["with_ai"] == ["Claude Opus 5"]
    # At the ref it was signed off at, it's current
    assert [s["status"] for s in then["validations"]] == ["current"]
    # Evidence on a branch is rechecked when the branch moves, though the
    # project's own commit hasn't
    (tmp_path / "result.json").write_text('{"r": 1}')
    repo.git.add("result.json")
    question["evidence"] = [
        {
            "kind": "value",
            "path": "result.json",
            "key": "r",
            "git_ref": "published",
        }
    ]
    question["validations"] = [{"by": ada, "date": "2026-10-05"}]
    with repo.git.custom_environment(
        GIT_COMMITTER_DATE="2099-01-01T00:00:00+00:00"
    ):
        commit("Cite the published result")
    repo.git.branch("published")
    statuses = []
    with patch("app.api.routes.projects.core.get_repo", return_value=repo):
        for moved in [False, True]:
            if moved:
                main = repo.active_branch.name
                repo.git.checkout("-q", "published")
                (tmp_path / "result.json").write_text('{"r": 2}')
                repo.git.add("result.json")
                with repo.git.custom_environment(
                    GIT_COMMITTER_DATE="2099-01-02T00:00:00+00:00"
                ):
                    repo.git.commit("-m", "Publish again")
                repo.git.checkout("-q", main)
            r = client.get(f"{base}/questions", headers=headers)
            assert r.status_code == 200, r.text
            statuses.append(r.json()[0]["validations"][0]["status"])
    assert statuses == ["current", "stale"]


def test_render_template() -> None:
    # A number in an answer is read out of the results file rather than
    # retyped, so the page can't show a figure the pipeline has moved past.
    from app.api.routes.projects.core import _render_template

    values = {"speedup": 3.2571, "launches": 1480000, "name": "RRTMGP"}
    assert (
        _render_template("{speedup:.1f}x faster on {name}", values)
        == "3.3x faster on RRTMGP"
    )
    # A format spec needs the value's own type, not a stringified copy
    assert _render_template("{launches:,}", values) == "1,480,000"
    # Nothing to fill, nothing to do
    assert _render_template("Plain prose.", values) == "Plain prose."
    assert _render_template(None, values) is None
    # For display: a name with no evidence, and a spec the value can't
    # satisfy, are left as written rather than breaking the page
    assert _render_template("{missing}", values) == "{missing}"
    assert _render_template("{name:.2f}", values) == "{name:.2f}"


def test_resolve_explanation() -> None:
    # An explanation is either the reasoning itself or a citation of the
    # file holding it. The file is not read: a document stays a document,
    # linked rather than spliced into the card.
    from app.api.routes.projects.core import _resolve_explanation

    assert _resolve_explanation("Because the slope is flat.") == (
        "Because the slope is flat.",
        None,
    )
    assert _resolve_explanation({"path": "docs/why.md"}) == (
        None,
        "docs/why.md",
    )
    # A file explanation is `{path: <string>}` and nothing else. Anything
    # that only resembles one is ignored rather than guessed at.
    assert _resolve_explanation(None) == (None, None)
    assert _resolve_explanation({}) == (None, None)
    assert _resolve_explanation({"path": ""}) == (None, None)
    assert _resolve_explanation({"path": 3}) == (None, None)
    assert _resolve_explanation({"path": "a.md", "title": "x"}) == (None, None)
    assert _resolve_explanation({"file": "a.md"}) == (None, None)
    assert _resolve_explanation(["a"]) == (None, None)


def test_build_question_evidence_resolves_figures_and_results() -> None:
    import base64
    import json

    from app.api.routes.projects.core import (
        _build_question_evidence,
        _EvidenceLookups,
    )
    from app.models.core import Figure, Publication, Result

    fig = Figure(path="figures/x.png", title="X")
    # Declared with the key the evidence cites: a result is identified by
    # (path, key), and this test used to assert that citing 'metrics.mean'
    # resolved to a whole-file result, which is the mislabeling that
    # fallback caused
    res = Result(
        path="results/summary.json", title="Summary", key="metrics.mean"
    )
    pub = Publication(path="paper/paper.pdf", title="Paper")
    evidence_ck = [
        {"kind": "figure", "path": "figures/x.png", "explanation": "shows x"},
        {
            "kind": "result",
            "path": "results/summary.json",
            "key": "metrics.mean",
        },
        {"kind": "publication", "path": "paper/paper.pdf"},
        {"kind": "figure", "path": "figures/missing.png"},
        {"kind": "bogus", "path": "whatever"},  # unknown kind, skipped
        "not-a-dict",  # skipped
    ]
    content = base64.b64encode(
        json.dumps({"metrics": {"mean": 3.14}}).encode()
    ).decode()
    fake_item = ContentsItem(
        name="summary.json",
        path="results/summary.json",
        type="file",
        size=1,
        in_repo=True,
        content=content,
        url=None,
        storage="git",
    )
    with patch(
        "app.api.routes.projects.core.app.projects.get_contents_from_repo",
        return_value=fake_item,
    ):
        evidence = _build_question_evidence(
            project=SimpleNamespace(),  # type: ignore
            repo=SimpleNamespace(),
            ref=None,
            evidence_ck=evidence_ck,
            lookups_by_ref={
                None: _EvidenceLookups(
                    figures_by_path={fig.path: fig},
                    results_by_path={(res.path, res.key): res},
                    tables_by_path={},
                    publications_by_path={pub.path: pub},
                    dvc_lock={},
                    stage_statuses={},
                    frozen_stages=set(),
                )
            },
            result_value_cache={},
            current_user=None,
        )
    assert len(evidence) == 4
    assert evidence[0].kind == "figure"
    assert evidence[0].figure is not None
    assert evidence[0].figure.path == "figures/x.png"
    assert evidence[0].explanation == "shows x"
    assert evidence[1].kind == "result"
    assert evidence[1].result is not None
    assert evidence[1].result.title == "Summary"
    assert evidence[1].key == "metrics.mean"
    # The nested key value is read from the result file and stringified.
    assert evidence[1].value == "3.14"
    assert evidence[2].kind == "publication"
    assert evidence[2].publication is not None
    assert evidence[2].publication.title == "Paper"
    # An unresolved figure path leaves the resolved figure as None.
    assert evidence[3].figure is None


def test_question_evidence_carries_pipeline_stage_status() -> None:
    from app.api.routes.projects.core import (
        _build_question_evidence,
        _EvidenceLookups,
    )
    from app.models.core import Figure
    from app.pipeline import StageStatus

    # One figure declaring its own stage, one the pipeline claims by path, and
    # one nothing produces.
    declared = Figure(
        path="figures/declared.png", title="Declared", stage="plot-declared"
    )
    matched = Figure(path="figures/matched.png", title="Matched")
    frozen = Figure(path="figures/frozen.png", title="Frozen")
    evidence_ck = [
        {"kind": "figure", "path": "figures/declared.png"},
        {"kind": "figure", "path": "figures/matched.png"},
        {"kind": "figure", "path": "figures/orphan.png"},
        {"kind": "figure", "path": "figures/frozen.png"},
        # The same frozen output, pinned: the ref says which version is
        # meant, so there's nothing left for the freeze to hide.
        {"kind": "figure", "path": "figures/frozen.png", "git_ref": "v1.0"},
    ]
    dvc_lock = {
        "stages": {
            "plot-matched": {"outs": [{"path": "figures/matched.png"}]},
            # Also produces the declared figure, and must lose to what the
            # figure itself says.
            "plot-by-path": {"outs": [{"path": "figures/declared.png"}]},
            "plot-frozen": {"outs": [{"path": "figures/frozen.png"}]},
        }
    }
    stage_statuses = {
        "plot-declared": StageStatus(status="up-to-date"),
        "plot-matched": StageStatus(
            status="stale", modified_inputs=["scripts/plot.py"]
        ),
        "plot-by-path": StageStatus(status="stale"),
        # Frozen reads as up-to-date forever, which is the whole problem.
        "plot-frozen": StageStatus(status="frozen"),
    }
    evidence = _build_question_evidence(
        project=SimpleNamespace(),  # type: ignore
        repo=SimpleNamespace(),
        ref=None,
        evidence_ck=evidence_ck,
        lookups_by_ref={
            None: _EvidenceLookups(
                figures_by_path={
                    declared.path: declared,
                    matched.path: matched,
                    frozen.path: frozen,
                },
                results_by_path={},
                tables_by_path={},
                publications_by_path={},
                dvc_lock=dvc_lock,
                stage_statuses=stage_statuses,
                frozen_stages={"plot-frozen"},
            ),
            # The pinned citation resolves at its own ref, where the stage is
            # just as frozen -- the ref is what settles it, not the status.
            "v1.0": _EvidenceLookups(
                figures_by_path={frozen.path: frozen},
                results_by_path={},
                tables_by_path={},
                publications_by_path={},
                dvc_lock=dvc_lock,
                stage_statuses=stage_statuses,
                frozen_stages={"plot-frozen"},
            ),
        },
        result_value_cache={},
        current_user=None,
    )
    assert evidence[0].stage == "plot-declared"
    assert evidence[0].stage_status is not None
    assert evidence[0].stage_status.status == "up-to-date"
    assert evidence[1].stage == "plot-matched"
    assert evidence[1].stage_status is not None
    assert evidence[1].stage_status.status == "stale"
    assert evidence[1].stage_status.modified_inputs == ["scripts/plot.py"]
    assert evidence[2].stage is None
    assert evidence[2].stage_status is None
    assert evidence[0].stale_reason is None
    assert evidence[1].stale_reason == "pipeline"
    # Nothing resolved for the orphan, so it's missing rather than merely
    # unattributed -- worse news than a stale stage, and it wins.
    assert evidence[2].stale_reason == "missing"
    assert evidence[3].stale_reason == "frozen"
    assert evidence[4].stale_reason is None


def test_apply_question_update_builds_object() -> None:
    from app.api.routes.projects.core import _apply_question_update
    from app.models.core import QuestionEvidencePost, QuestionPut

    req = QuestionPut(
        question="How does x affect y?",
        hypothesis="linear",
        answer="quadratic",
        evidence=[
            QuestionEvidencePost(
                kind="figure", path="figures/x.png", explanation="shows x"
            ),
            QuestionEvidencePost(
                kind="result", path="results/summary.json", key="mean"
            ),
        ],
    )
    # A bare-string question is promoted to an object with all fields set.
    out = _apply_question_update("old question?", req)
    assert out == {
        "question": "How does x affect y?",
        "hypothesis": "linear",
        "answer": "quadratic",
        "evidence": [
            {
                "kind": "figure",
                "path": "figures/x.png",
                "explanation": "shows x",
            },
            {"kind": "result", "path": "results/summary.json", "key": "mean"},
        ],
    }
    # A conditional answer sent back as the branch it rendered to is kept,
    # while an edited answer replaces it
    conditional = {"if p < 0.05": "yes", "else": "no"}
    existing = {"question": "q?", "answer": conditional}
    out = _apply_question_update(
        existing, QuestionPut(answer="no"), rendered_answer="no"
    )
    assert isinstance(out, dict) and out["answer"] == conditional
    out = _apply_question_update(
        existing, QuestionPut(answer="maybe"), rendered_answer="no"
    )
    assert isinstance(out, dict) and out["answer"] == "maybe"
    # The approach is kept when not sent, so an older client can't clear
    # it, set when sent, and cleared when sent empty; sign-offs are kept
    signed = {
        "question": "q?",
        "approach": "Run it.",
        "validations": [{"by": {"name": "Ada"}, "date": "2026-10-04"}],
    }
    out = _apply_question_update(signed, QuestionPut())
    assert isinstance(out, dict) and out["approach"] == "Run it."
    assert out["validations"] == signed["validations"]
    out = _apply_question_update(signed, QuestionPut(approach="Fit it."))
    assert isinstance(out, dict) and out["approach"] == "Fit it."
    out = _apply_question_update(signed, QuestionPut(approach=""))
    assert isinstance(out, dict) and "approach" not in out


def test_apply_question_update_figure_evidence_drops_key() -> None:
    from app.api.routes.projects.core import _apply_question_update
    from app.models.core import QuestionEvidencePost, QuestionPut

    req = QuestionPut(
        evidence=[
            QuestionEvidencePost(
                kind="figure", path="figures/x.png", key="ignored"
            )
        ]
    )
    out = _apply_question_update("q?", req)
    assert isinstance(out, dict)
    assert out["evidence"] == [{"kind": "figure", "path": "figures/x.png"}]


def test_apply_question_update_collapses_to_string_when_cleared() -> None:
    from app.api.routes.projects.core import _apply_question_update
    from app.models.core import QuestionPut

    existing = {
        "question": "q?",
        "hypothesis": "h",
        "answer": "a",
        "evidence": [{"kind": "figure", "path": "x"}],
    }
    # Empty request clears hypothesis/answer/evidence and collapses to a string.
    out = _apply_question_update(existing, QuestionPut())
    assert out == "q?"


def _make_fake_repo(working_dir: str) -> SimpleNamespace:
    """A repo stand-in whose git calls are no-ops but whose working_dir is a
    real temp dir, so route file writes land somewhere we can read back.
    """
    return SimpleNamespace(
        working_dir=working_dir,
        active_branch=SimpleNamespace(name="main"),
        head=SimpleNamespace(commit=SimpleNamespace(hexsha="0" * 40)),
        ignored=lambda *a, **k: [],
        git=SimpleNamespace(
            add=lambda *a, **k: None,
            commit=lambda *a, **k: None,
            push=lambda *a, **k: None,
            # Pretend the staged .bib changed, so sync commits.
            diff=lambda *a, **k: "references.bib",
        ),
    )


def test_post_project_zotero_import_whole_collection(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: {},
        ),
        patch(
            "app.api.routes.projects.core.users"
            ".get_zotero_api_key_and_user_id",
            return_value=("KEY", "999"),
        ),
        patch(
            "app.api.routes.projects.core.zotero.get_collection_name",
            return_value="My Collection",
        ),
        patch(
            "app.api.routes.projects.core.zotero.get_collection_items",
            return_value=(
                [
                    {
                        "item_key": "IT1",
                        "bibtex": "@article{a, title={A}}",
                        "data": {},
                        "num_children": 0,
                    }
                ],
                4021,
            ),
        ) as mock_items,
        patch(
            "app.api.routes.projects.core.zotero.build_item_maps",
            return_value=(
                {
                    "a": {
                        "item_key": "IT1",
                        "pdf_attachment_keys": [],
                        "note_keys": [],
                    }
                },
                {},
            ),
        ),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.post(
            f"{base}/zotero/imports",
            headers=headers,
            json={
                "library_type": "user",
                "library_id": "999",
                "collection_key": "ABCD1234",
            },
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["path"] == "references.bib"
    assert body["zotero"]["collection_key"] == "ABCD1234"
    assert body["zotero"]["collection_name"] == "My Collection"
    assert body["zotero"]["last_sync_version"] == 4021
    # Whole-collection mode pulls the existing collection directly.
    assert mock_items.call_args.kwargs["collection_key"] == "ABCD1234"
    assert body["zotero"]["last_synced"]
    # The .bib file was written, reformatted with indentation.
    bib_text = (tmp_path / "references.bib").read_text()
    assert "@article{a," in bib_text
    assert "  title = {A}," in bib_text
    # The item map lands in the gitignored .calkit/zotero/items.json.
    import json as _json

    items_info = _json.loads(
        (tmp_path / ".calkit" / "zotero" / "items.json").read_text()
    )
    assert items_info["references.bib"]["a"]["item_key"] == "IT1"
    # calkit.yaml just lists the path; no Zotero details leak into it.
    ck_info = ryaml.load((tmp_path / "calkit.yaml").read_text())
    assert ck_info["references"][0] == {"path": "references.bib"}
    # The entire private link + sync bookkeeping lands in sync.json.
    import json as _json

    sync_info = _json.loads(
        (tmp_path / ".calkit" / "zotero" / "sync.json").read_text()
    )["references.bib"]
    assert sync_info["library_type"] == "user"
    assert sync_info["library_id"] == "999"
    assert sync_info["collection_key"] == "ABCD1234"
    assert sync_info["collection_name"] == "My Collection"
    assert sync_info["last_sync_version"] == 4021
    assert sync_info["user_id"] == "999"
    assert sync_info["last_synced"]


def test_post_project_zotero_import_subset_creates_collection(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: {},
        ),
        patch(
            "app.api.routes.projects.core.users"
            ".get_zotero_api_key_and_user_id",
            return_value=("KEY", "999"),
        ),
        patch(
            "app.api.routes.projects.core.zotero.create_collection",
            return_value="NEWKEY01",
        ) as mock_create,
        patch(
            "app.api.routes.projects.core.zotero.add_items_to_collection",
        ) as mock_add,
        patch(
            "app.api.routes.projects.core.zotero.get_collection_items",
            return_value=(
                [
                    {
                        "item_key": "IT2",
                        "bibtex": "@book{b, title={B}}",
                        "data": {},
                        "num_children": 0,
                    }
                ],
                5000,
            ),
        ),
        patch(
            "app.api.routes.projects.core.zotero.build_item_maps",
            return_value=({}, {}),
        ),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.post(
            f"{base}/zotero/imports",
            headers=headers,
            json={
                "library_type": "user",
                "library_id": "999",
                "item_keys": ["K1", "K2"],
            },
        )
    assert r.status_code == 200, r.text
    body = r.json()
    # Subset mode creates a dedicated collection named for the project.
    expected_name = f"Calkit: {owner_name}/{project.name}"
    assert mock_create.call_args.kwargs["name"] == expected_name
    assert mock_add.call_args.kwargs["item_keys"] == ["K1", "K2"]
    assert mock_add.call_args.kwargs["collection_key"] == "NEWKEY01"
    assert body["zotero"]["collection_key"] == "NEWKEY01"
    assert body["zotero"]["collection_name"] == expected_name


def test_post_project_zotero_sync_pulls_collection(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    _write_zotero_link(tmp_path)
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: _zotero_linked_ck_info(),
        ),
        patch(
            "app.api.routes.projects.core.users"
            ".get_zotero_api_key_and_user_id",
            return_value=("KEY", "999"),
        ),
        patch(
            "app.api.routes.projects.core.zotero.get_collection_items",
            return_value=(
                [
                    {
                        "item_key": "IT1",
                        "bibtex": "@article{a, title={A2}}",
                        "data": {},
                        "num_children": 0,
                    }
                ],
                4099,
            ),
        ) as mock_items,
        patch(
            "app.api.routes.projects.core.zotero.get_deleted_item_keys",
            return_value=[],
        ),
        patch(
            "app.api.routes.projects.core.zotero.get_collection_name",
            return_value="My Collection",
        ),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.post(
            f"{base}/zotero/syncs",
            headers=headers,
            json={"path": "references.bib"},
        )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["last_sync_version"] == 4099
    assert body["committed"] is True
    assert mock_items.call_args.kwargs["collection_key"] == "ABCD1234"
    bib_text = (tmp_path / "references.bib").read_text()
    assert "@article{a," in bib_text
    assert "  title = {A2}," in bib_text


def test_post_project_zotero_sync_requires_link(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: {"references": [{"path": "x.bib"}]},
        ),
        patch(
            "app.api.routes.projects.core.users"
            ".get_zotero_api_key_and_user_id",
            return_value=("KEY", "999"),
        ),
    ):
        r = client.post(
            f"{base}/zotero/syncs",
            headers=headers,
            json={"path": "x.bib"},
        )
    assert r.status_code == 404


def _zotero_linked_ck_info() -> dict:
    return {"references": [{"path": "references.bib"}]}


def _write_zotero_link(
    tmp_path, path: str = "references.bib", last_sync_version: int = 5
) -> None:
    """Seed the private Zotero link in .calkit/zotero/sync.json for a test."""
    zotero.write_sync_info(
        str(tmp_path),
        {
            path: {
                "library_type": "user",
                "library_id": "999",
                "collection_key": "ABCD1234",
                "collection_name": "My Collection",
                "user_id": "999",
                "last_sync_version": last_sync_version,
                "last_synced": "2020-01-01T00:00:00",
            }
        },
    )


def test_get_project_zotero_item_pdf(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    # An items map with a PDF attachment for citekey "a".
    zotero.write_items_info(
        str(tmp_path),
        {
            "references.bib": {
                "a": {
                    "item_key": "IT1",
                    "pdf_attachment_keys": ["ATT1"],
                    "note_keys": [],
                }
            }
        },
    )
    _write_zotero_link(tmp_path)
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: _zotero_linked_ck_info(),
        ),
        patch(
            "app.api.routes.projects.core.users"
            ".get_zotero_api_key_and_user_id",
            return_value=("KEY", "999"),
        ),
        patch(
            "app.api.routes.projects.core.zotero.stream_attachment",
            return_value=(iter([b"%PDF-1.4 fake"]), "application/pdf", "13"),
        ) as mock_dl,
    ):
        r = client.get(
            f"{base}/zotero/items/a/pdf?path=references.bib",
            headers=headers,
        )
        # A citekey with no PDF attachment 404s.
        r2 = client.get(
            f"{base}/zotero/items/missing/pdf?path=references.bib",
            headers=headers,
        )
        # A negative index is rejected rather than wrapping to the last one.
        r3 = client.get(
            f"{base}/zotero/items/a/pdf?path=references.bib&index=-1",
            headers=headers,
        )
    assert r.status_code == 200, r.text
    assert r.content == b"%PDF-1.4 fake"
    assert r.headers["content-type"] == "application/pdf"
    assert mock_dl.call_args.kwargs["attachment_key"] == "ATT1"
    assert r2.status_code == 404
    assert r3.status_code == 422


def test_put_project_zotero_item_notes(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    (tmp_path / "references.bib").write_text(
        "@article{a,\n  title = {A},\n}\n"
    )
    zotero.write_items_info(
        str(tmp_path),
        {
            "references.bib": {
                "a": {
                    "item_key": "IT1",
                    "pdf_attachment_keys": [],
                    "note_keys": ["N1"],
                }
            }
        },
    )
    _write_zotero_link(tmp_path)
    # Zotero currently has one note child; positional sync updates it and
    # creates a second for the extra note.
    existing_children = [
        {
            "key": "N1",
            "version": 3,
            "data": {"itemType": "note", "note": "<p>old</p>"},
        }
    ]
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: _zotero_linked_ck_info(),
        ),
        patch(
            "app.api.routes.projects.core.users"
            ".get_zotero_api_key_and_user_id",
            return_value=("KEY", "999"),
        ),
        patch(
            "app.api.routes.projects.core.zotero.update_note"
        ) as mock_update,
        patch(
            "app.api.routes.projects.core.zotero.create_note"
        ) as mock_create,
        patch(
            "app.api.routes.projects.core.zotero.get_item_children",
            return_value=existing_children,
        ),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.put(
            f"{base}/references/items/a/notes",
            headers=headers,
            json={
                "path": "references.bib",
                "notes": [
                    {"text": "updated"},
                    {"text": "brand new"},
                ],
            },
        )
    assert r.status_code == 200, r.text
    # Both notes land in the .bib comment field, separated by a rule.
    bib_text = (tmp_path / "references.bib").read_text()
    assert "updated" in bib_text
    assert "---" in bib_text
    assert "brand new" in bib_text
    # Positional sync: the existing note is updated, the extra one created.
    assert mock_update.call_args.kwargs["note_key"] == "N1"
    assert mock_update.call_args.kwargs["html"] == "<p>updated</p>"
    assert mock_create.call_args.kwargs["html"] == "<p>brand new</p>"


def test_get_project_reference_notes_from_comment(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    (tmp_path / "references.bib").write_text(
        "@article{a,\n  comment = {first note\n\n---\n\nsecond note},\n}\n"
    )
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
    ):
        r = client.get(
            f"{base}/references/items/a/notes?path=references.bib",
            headers=headers,
        )
    assert r.status_code == 200, r.text
    notes = r.json()["notes"]
    assert [n["text"] for n in notes] == ["first note", "second note"]


def test_reference_note_highlight_round_trip(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    (tmp_path / "references.bib").write_text(
        "@article{a,\n  title = {A},\n}\n"
    )
    position = {"pageNumber": 2, "boundingRect": {"x1": 1.0, "y1": 2.0}}
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: {
                "references": [{"path": "references.bib"}]
            },
        ),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.put(
            f"{base}/references/items/a/notes",
            headers=headers,
            json={
                "path": "references.bib",
                "notes": [
                    {
                        "text": "a note on this passage",
                        "highlight": {
                            "position": position,
                            "quote": "the highlighted text",
                        },
                    },
                    {"text": "a plain note"},
                ],
            },
        )
        assert r.status_code == 200, r.text
        # The anchor is encoded in the .bib comment as an HTML comment.
        bib_text = (tmp_path / "references.bib").read_text()
        assert "<!-- calkit-highlight:" in bib_text
        assert "> the highlighted text" in bib_text
        # Reading it back reconstructs the highlight.
        r = client.get(
            f"{base}/references/items/a/notes?path=references.bib",
            headers=headers,
        )
    assert r.status_code == 200, r.text
    notes = r.json()["notes"]
    assert notes[0]["highlight"]["position"] == position
    assert notes[0]["highlight"]["quote"] == "the highlighted text"
    assert notes[0]["text"] == "a note on this passage"
    assert notes[1]["highlight"] is None


def test_reference_notes_non_linked_use_comment_field(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    # A plain .bib with no Zotero link.
    (tmp_path / "references.bib").write_text(
        "@article{smith2020,\n  title = {A Title},\n}\n"
    )
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: {
                "references": [{"path": "references.bib"}]
            },
        ),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        # Initially no note.
        r = client.get(
            f"{base}/references/items/smith2020/notes?path=references.bib",
            headers=headers,
        )
        assert r.status_code == 200, r.text
        assert r.json()["notes"] == []
        # Save a note -> written to the BibTeX comment field.
        r = client.put(
            f"{base}/references/items/smith2020/notes",
            headers=headers,
            json={
                "path": "references.bib",
                "notes": [{"text": "My private note"}],
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["notes"][0]["text"] == "My private note"
    bib_text = (tmp_path / "references.bib").read_text()
    assert "comment = {My private note}," in bib_text


def test_format_bib_indents_and_wraps() -> None:
    raw = (
        "@article{k, title={"
        + "word " * 40
        + "}, journal={Nature}, year=2020}"
    )
    out = zotero.format_bib(raw)
    assert "@article{k," in out
    assert "  journal = {Nature}," in out
    assert all(len(line) <= 80 for line in out.splitlines())


def test_latex_to_text_strips_markup_for_zotero() -> None:
    # Protective braces and escaped braces (from a Zotero round-trip) must
    # reduce to plain text, so we never push LaTeX back to Zotero.
    assert zotero.latex_to_text("{2D} {CFD} simulation") == "2D CFD simulation"
    assert (
        zotero.latex_to_text("A title for \\{{Cool}\\}") == "A title for Cool"
    )


def test_zotero_notes_to_local_reattaches_anchors() -> None:
    # A pulled Zotero note whose key has a stored anchor gets the anchor back,
    # and the blockquote mirroring the quote is stripped to avoid duplication.
    notes = [
        {
            "key": "N1",
            "html": "<blockquote><p>the quote</p></blockquote><p>body</p>",
        },
        {"key": "N2", "html": "<p>plain</p>"},
    ]
    anchors = {"N1": {"position": {"pageNumber": 1}, "quote": "the quote"}}
    result = zotero.zotero_notes_to_local(notes, anchors)
    assert result[0]["highlight"] == anchors["N1"]
    assert result[0]["text"] == "body"
    assert result[1]["highlight"] is None
    assert result[1]["text"] == "plain"


def test_apply_bibtex_fields_sends_plain_text() -> None:
    template = {"title": "", "creators": [{"creatorType": "author"}]}
    item = dict(template)
    zotero._apply_bibtex_fields(
        item, template, {"title": "{2D} {CFD}", "author": "Doe, Jane"}
    )
    assert item["title"] == "2D CFD"
    assert item["creators"] == [
        {"creatorType": "author", "firstName": "Jane", "lastName": "Doe"}
    ]


def test_apply_bibtex_fields_partial_update_keeps_creators() -> None:
    # An update that doesn't include author/editor must not wipe existing
    # creators (a partial PATCH shouldn't clobber unspecified fields).
    template = {
        "title": "",
        "date": "",
        "creators": [{"creatorType": "author"}],
    }
    item = {"creators": [{"creatorType": "author", "lastName": "Existing"}]}
    zotero._apply_bibtex_fields(item, template, {"year": "2020"})
    assert item["creators"] == [
        {"creatorType": "author", "lastName": "Existing"}
    ]
    assert item["date"] == "2020"


def test_format_bib_is_idempotent() -> None:
    # Reformatting an already-formatted .bib must not change it: no de-indenting
    # wrapped values and no flipping field order (which would churn diffs).
    raw = (
        "@article{k,\n"
        "  year = {2020},\n"
        "  title = {" + "word " * 40 + "},\n"
        "  comment = {A note.\n\nAnother note.},\n"
        "  author = {Doe, Jane and Roe, Richard},\n"
        "}\n"
    )
    once = zotero.format_bib(raw)
    twice = zotero.format_bib(once)
    assert once == twice
    # Source field order is preserved (year, title, comment, author).
    field_lines = [
        ln.split("=")[0].strip() for ln in once.splitlines() if " = {" in ln
    ]
    assert field_lines == ["year", "title", "comment", "author"]
    # The multi-line comment/note stays verbatim.
    assert "A note.\n\nAnother note." in once


def test_post_and_put_reference_item(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    # An existing entry with a note in its comment field.
    (tmp_path / "references.bib").write_text(
        "@article{old,\n  title = {Old Title},\n  comment = {my note},\n}\n"
    )
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        # Add a new entry.
        r = client.post(
            f"{base}/references/items",
            headers=headers,
            json={
                "path": "references.bib",
                "type": "book",
                "key": "smith2020",
                "fields": {"title": "A Book", "year": "2020"},
            },
        )
        assert r.status_code == 200, r.text
        text = (tmp_path / "references.bib").read_text()
        assert "@book{smith2020," in text
        assert "  title = {A Book}," in text
        # Adding a duplicate key conflicts.
        r = client.post(
            f"{base}/references/items",
            headers=headers,
            json={
                "path": "references.bib",
                "key": "smith2020",
                "fields": {"title": "Another"},
            },
        )
        assert r.status_code == 409
        # Edit the original entry, renaming its key and a field; its note
        # (comment) must survive.
        r = client.put(
            f"{base}/references/items/old",
            headers=headers,
            json={
                "path": "references.bib",
                "type": "article",
                "key": "older",
                "fields": {"title": "New Title"},
            },
        )
    assert r.status_code == 200, r.text
    text = (tmp_path / "references.bib").read_text()
    assert "@article{older," in text
    assert "  title = {New Title}," in text
    assert "comment = {my note}" in text
    assert "@article{old," not in text


def test_put_reference_item_no_change_does_not_error(
    client: TestClient, db: Session, tmp_path
) -> None:
    # Re-saving an entry with identical fields leaves the tree clean; the route
    # must skip the commit rather than 500 on an empty commit.
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    fake_repo.git.diff = lambda *a, **k: ""  # nothing staged -> no commit
    (tmp_path / "references.bib").write_text(
        "@article{same,\n  title = {Same},\n}\n"
    )
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.put(
            f"{base}/references/items/same",
            headers=headers,
            json={
                "path": "references.bib",
                "type": "article",
                "key": "same",
                "fields": {"title": "Same"},
            },
        )
    assert r.status_code == 200, r.text


def test_delete_project_reference_item(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    (tmp_path / "references.bib").write_text(
        "@article{keep,\n  title = {Keep},\n}\n\n"
        "@article{drop,\n  title = {Drop},\n}\n"
    )
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        # Deleting a missing entry 404s.
        r_missing = client.delete(
            f"{base}/references/items/nope?path=references.bib",
            headers=headers,
        )
        r = client.delete(
            f"{base}/references/items/drop?path=references.bib",
            headers=headers,
        )
    assert r_missing.status_code == 404
    assert r.status_code == 200, r.text
    text = (tmp_path / "references.bib").read_text()
    assert "@article{keep," in text
    assert "@article{drop," not in text


def test_add_reference_creates_zotero_item_when_linked(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    (tmp_path / "references.bib").write_text("")
    _write_zotero_link(tmp_path)
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: _zotero_linked_ck_info(),
        ),
        patch(
            "app.api.routes.projects.core.users"
            ".get_zotero_api_key_and_user_id",
            return_value=("KEY", "999"),
        ),
        patch(
            "app.api.routes.projects.core.zotero.create_item",
            return_value="IT_NEW",
        ) as mock_create,
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.post(
            f"{base}/references/items",
            headers=headers,
            json={
                "path": "references.bib",
                "type": "article",
                "key": "supercool2020",
                "fields": {"title": "Cool"},
            },
        )
    assert r.status_code == 200, r.text
    assert mock_create.call_args.kwargs["collection_key"] == "ABCD1234"
    # The mapping is recorded under the user's local key, which the .bib keeps.
    items = zotero.read_items_info(str(tmp_path))
    assert items["references.bib"]["supercool2020"]["item_key"] == "IT_NEW"
    assert (
        "@article{supercool2020," in (tmp_path / "references.bib").read_text()
    )


def test_delete_reference_deletes_zotero_item_when_linked(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    (tmp_path / "references.bib").write_text(
        "@article{gone,\n  title = {Gone},\n}\n"
    )
    zotero.write_items_info(
        str(tmp_path), {"references.bib": {"gone": {"item_key": "IT_GONE"}}}
    )
    _write_zotero_link(tmp_path)
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: _zotero_linked_ck_info(),
        ),
        patch(
            "app.api.routes.projects.core.users"
            ".get_zotero_api_key_and_user_id",
            return_value=("KEY", "999"),
        ),
        patch(
            "app.api.routes.projects.core.zotero.delete_item"
        ) as mock_delete,
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.delete(
            f"{base}/references/items/gone?path=references.bib",
            headers=headers,
        )
    assert r.status_code == 200, r.text
    assert mock_delete.call_args.kwargs["item_key"] == "IT_GONE"
    items = zotero.read_items_info(str(tmp_path))
    assert "gone" not in items.get("references.bib", {})


def test_zotero_sync_merges_changes_per_item(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    # A locally-keyed entry mapped to a Zotero item, plus one to be deleted.
    (tmp_path / "references.bib").write_text(
        "@article{localkey,\n  title = {Old Title},\n}\n\n"
        "@article{stale,\n  title = {To Delete},\n}\n"
    )
    zotero.write_items_info(
        str(tmp_path),
        {
            "references.bib": {
                "localkey": {"item_key": "IT1"},
                "stale": {"item_key": "IT2"},
            }
        },
    )
    _write_zotero_link(tmp_path)
    changed = [
        {
            "item_key": "IT1",
            "bibtex": "@article{zkey,\n  title = {New Title}\n}",
            "data": {},
            "num_children": 0,
        }
    ]
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: _zotero_linked_ck_info(),
        ),
        patch(
            "app.api.routes.projects.core.users"
            ".get_zotero_api_key_and_user_id",
            return_value=("KEY", "999"),
        ),
        patch(
            "app.api.routes.projects.core.zotero.get_collection_items",
            return_value=(changed, 9),
        ),
        patch(
            "app.api.routes.projects.core.zotero.get_deleted_item_keys",
            return_value=["IT2"],
        ),
        patch(
            "app.api.routes.projects.core.zotero.get_collection_name",
            return_value="My Collection",
        ),
        patch(
            "app.api.routes.projects.core.zotero.build_item_info",
            return_value=(
                {
                    "item_key": "IT1",
                    "pdf_attachment_keys": [],
                    "note_keys": [],
                },
                [],
            ),
        ),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.post(
            f"{base}/zotero/syncs",
            headers=headers,
            json={"path": "references.bib"},
        )
    assert r.status_code == 200, r.text
    text = (tmp_path / "references.bib").read_text()
    # The changed item is updated in place under the local key (not Zotero's).
    assert "@article{localkey," in text
    assert "New Title" in text
    assert "zkey" not in text
    # The item deleted on Zotero is removed locally.
    assert "@article{stale," not in text


def test_zotero_sync_pulls_note_edits(
    client: TestClient, db: Session, tmp_path
) -> None:
    # A note edited on Zotero changes only the note child item (the parent's
    # version is untouched), so sync must still refresh the parent's notes.
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    (tmp_path / "references.bib").write_text(
        "@article{localkey,\n  title = {T},\n  comment = {Old note},\n}\n"
    )
    zotero.write_items_info(
        str(tmp_path),
        {
            "references.bib": {
                "localkey": {"item_key": "IT1", "note_keys": ["NOTE1"]}
            }
        },
    )
    _write_zotero_link(tmp_path)
    # The note carries a highlight anchor Zotero can't store, kept by note key.
    zotero.write_note_anchors(
        str(tmp_path),
        {"NOTE1": {"position": {"pageNumber": 1}, "quote": "ctx"}},
    )
    # Only the note child comes back changed (no top-level bibtex).
    changed = [
        {
            "item_key": "NOTE1",
            "bibtex": "",
            "data": {"parentItem": "IT1", "itemType": "note"},
            "num_children": 0,
        }
    ]
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: _zotero_linked_ck_info(),
        ),
        patch(
            "app.api.routes.projects.core.users"
            ".get_zotero_api_key_and_user_id",
            return_value=("KEY", "999"),
        ),
        patch(
            "app.api.routes.projects.core.zotero.get_collection_items",
            return_value=(changed, 9),
        ),
        patch(
            "app.api.routes.projects.core.zotero.get_deleted_item_keys",
            return_value=[],
        ),
        patch(
            "app.api.routes.projects.core.zotero.get_collection_name",
            return_value="My Collection",
        ),
        patch(
            "app.api.routes.projects.core.zotero.build_item_info",
            return_value=(
                {
                    "item_key": "IT1",
                    "pdf_attachment_keys": [],
                    "note_keys": ["NOTE1"],
                },
                [{"key": "NOTE1", "html": "<p>Updated note</p>"}],
            ),
        ),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.post(
            f"{base}/zotero/syncs",
            headers=headers,
            json={"path": "references.bib"},
        )
    assert r.status_code == 200, r.text
    text = (tmp_path / "references.bib").read_text()
    assert "Updated note" in text
    assert "Old note" not in text
    # The highlight anchor survives the sync (re-attached by note key).
    assert "calkit-highlight" in text


def test_post_project_zotero_import_rejects_both_modes(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.users"
            ".get_zotero_api_key_and_user_id",
            return_value=("KEY", "999"),
        ),
    ):
        r = client.post(
            f"{base}/zotero/imports",
            headers=headers,
            json={
                "library_type": "user",
                "library_id": "999",
                "collection_key": "ABCD1234",
                "item_keys": ["K1"],
            },
        )
    assert r.status_code == 422


def test_post_project_zotero_import_conflict_then_overwrite(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    # A .bib already present on disk.
    (tmp_path / "references.bib").write_text("@article{old}\n")
    body = {
        "library_type": "user",
        "library_id": "999",
        "collection_key": "ABCD1234",
    }
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: {},
        ),
        patch(
            "app.api.routes.projects.core.users"
            ".get_zotero_api_key_and_user_id",
            return_value=("KEY", "999"),
        ),
        patch(
            "app.api.routes.projects.core.zotero.get_collection_name",
            return_value="My Collection",
        ),
        patch(
            "app.api.routes.projects.core.zotero.get_collection_items",
            return_value=(
                [
                    {
                        "item_key": "IT1",
                        "bibtex": "@article{new, title={New}}",
                        "data": {},
                        "num_children": 0,
                    }
                ],
                7,
            ),
        ) as mock_items,
        patch(
            "app.api.routes.projects.core.zotero.build_item_maps",
            return_value=({}, {}),
        ),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        # Without overwrite, the existing file blocks the import, and we never
        # reach Zotero.
        r = client.post(f"{base}/zotero/imports", headers=headers, json=body)
        assert r.status_code == 409, r.text
        assert mock_items.call_count == 0
        # With overwrite, it replaces the file.
        r = client.post(
            f"{base}/zotero/imports",
            headers=headers,
            json={**body, "overwrite": True},
        )
    assert r.status_code == 200, r.text
    assert "@article{new," in (tmp_path / "references.bib").read_text()


def test_post_project_references_creates_collection(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: {},
        ),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.post(
            f"{base}/references",
            headers=headers,
            json={"path": "refs/lit.bib"},
        )
    assert r.status_code == 200, r.text
    assert r.json()["path"] == "refs/lit.bib"
    assert (tmp_path / "refs" / "lit.bib").is_file()
    ck_info = ryaml.load((tmp_path / "calkit.yaml").read_text())
    assert ck_info["references"] == [{"path": "refs/lit.bib"}]


def test_post_project_references_existing_path_conflicts(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    # A file on disk that isn't declared in calkit.yaml, alongside an empty
    # "references:" key, which parses to None. Creating over it must 409, not
    # 500 on the None.
    (tmp_path / "references.bib").write_text("@article{x}\n")
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: {"references": None},
        ),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.post(
            f"{base}/references",
            headers=headers,
            json={"path": "references.bib"},
        )
    assert r.status_code == 409, r.text


def test_post_project_references_labels_existing_file(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    # An existing .bib file that isn't yet declared in calkit.yaml.
    (tmp_path / "references.bib").write_text("@article{x}\n")
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: {},
        ),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.post(
            f"{base}/references",
            headers=headers,
            json={"path": "references.bib", "label_existing": True},
        )
    assert r.status_code == 200, r.text
    # The file is preserved (not blanked out) and registered.
    assert (tmp_path / "references.bib").read_text() == "@article{x}\n"
    ck_info = ryaml.load((tmp_path / "calkit.yaml").read_text())
    assert ck_info["references"] == [{"path": "references.bib"}]


def test_post_project_references_label_existing_missing_file(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: {},
        ),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.post(
            f"{base}/references",
            headers=headers,
            json={"path": "missing.bib", "label_existing": True},
        )
    assert r.status_code == 404, r.text


def test_delete_project_references_collection(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    (tmp_path / "references.bib").write_text(
        "@article{a,\n  title = {A},\n}\n"
    )
    zotero.write_items_info(
        str(tmp_path),
        {"references.bib": {"a": {"item_key": "IT1", "note_keys": ["N1"]}}},
    )
    zotero.write_note_anchors(
        str(tmp_path), {"N1": {"position": {"pageNumber": 1}, "quote": "q"}}
    )
    _write_zotero_link(tmp_path)
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: {
                "references": [{"path": "references.bib"}]
            },
        ),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.delete(
            f"{base}/references?path=references.bib", headers=headers
        )
    assert r.status_code == 200, r.text
    # The .bib, its calkit.yaml entry, and all Zotero state are gone.
    assert not (tmp_path / "references.bib").exists()
    ck_info = ryaml.load((tmp_path / "calkit.yaml").read_text())
    assert ck_info["references"] == []
    assert "references.bib" not in zotero.read_items_info(str(tmp_path))
    assert "references.bib" not in zotero.read_sync_info(str(tmp_path))
    assert "N1" not in zotero.read_note_anchors(str(tmp_path))


def test_delete_project_references_collection_missing(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: {"references": []},
        ),
        patch("app.api.routes.projects.core.mixpanel.track"),
    ):
        r = client.delete(f"{base}/references?path=nope.bib", headers=headers)
    assert r.status_code == 404, r.text


def _make_stage_repo(working_dir: str, dirty: bool = True) -> SimpleNamespace:
    """A repo stand-in for the pipeline stage routes.

    Like _make_fake_repo, but with the is_dirty() the stage PUT checks
    before committing.
    """
    repo = _make_fake_repo(working_dir)
    repo.is_dirty = lambda *a, **k: dirty
    return repo


def test_project_pipeline_stage_edit(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    base = f"/projects/{owner_name}/{project.name}"
    stages_url = f"{base}/pipeline/stages"
    fake_repo = _make_stage_repo(str(tmp_path))
    # A paper whose class file is only discoverable by reading the source,
    # plus a style file the class itself pulls in and a figure directory
    (tmp_path / "paper").mkdir()
    (tmp_path / "paper" / "figures").mkdir()
    (tmp_path / "paper" / "figures" / "fig.pdf").write_bytes(b"%PDF-1.4")
    (tmp_path / "paper" / "paper.tex").write_text(
        "\\documentclass{jfm}\n"
        "\\usepackage{graphicx}\n"
        "% \\usepackage{commented}\n"
        "\\includegraphics{figures/fig}\n"
        "\\begin{document}\\end{document}\n"
    )
    (tmp_path / "paper" / "jfm.cls").write_text("\\usepackage{upmath}\n")
    (tmp_path / "paper" / "upmath.sty").write_text("% nothing\n")
    (tmp_path / "paper" / "commented.sty").write_text("% nothing\n")
    # As written by an older Calkit: optional fields spelled out as nulls,
    # and target_path deliberately last so ordering is observable
    stage_yaml = (
        "kind: latex\n"
        "environment: tex\n"
        "wdir: null\n"
        "iterate_over: null\n"
        "always_run: false\n"
        "outputs:\n"
        "  - paper/paper.pdf\n"
        "target_path: paper/paper.tex\n"
    )
    ck_info = {"pipeline": {"stages": {"paper": ryaml.load(stage_yaml)}}}

    def fake_ck_info(*args, **kwargs) -> dict:
        return ck_info

    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=fake_ck_info,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            side_effect=fake_ck_info,
        ),
        # Saving recompiles dvc.yaml from the whole project, which this
        # stand-in repo can't support; the compile has its own tests
        patch("app.api.routes.projects.core.calkit.pipeline.to_dvc"),
    ):
        # Reading a stage hands it back as written: nothing reordered and
        # nothing removed, since tidying is the user's call
        r = client.get(f"{stages_url}/paper", headers=headers)
        assert r.status_code == 200, r.text
        assert r.json()["name"] == "paper"
        as_written = r.json()["yaml"]
        assert list(ryaml.load(as_written)) == [
            "kind",
            "environment",
            "wdir",
            "iterate_over",
            "always_run",
            "outputs",
            "target_path",
        ]
        # A stage that doesn't exist is a 404, not an empty editor
        r404 = client.get(f"{stages_url}/nope", headers=headers)
        assert r404.status_code == 404
        # Detection finds the class file and what the class itself loads,
        # skipping TeX Live packages and commented-out ones
        r = client.post(
            f"{stages_url}/paper/detect-inputs",
            headers=headers,
            json={"yaml": as_written},
        )
        assert r.status_code == 200, r.text
        assert r.json()["changed"] == [
            "paper/figures/fig.pdf",
            "paper/jfm.cls",
            "paper/upmath.sty",
        ]
        detected_yaml = r.json()["yaml"]
        # The keys that were there keep their order; inputs is appended
        assert list(ryaml.load(detected_yaml))[:7] == [
            "kind",
            "environment",
            "wdir",
            "iterate_over",
            "always_run",
            "outputs",
            "target_path",
        ]
        # Detecting again adds nothing
        r2 = client.post(
            f"{stages_url}/paper/detect-inputs",
            headers=headers,
            json={"yaml": detected_yaml},
        )
        assert r2.status_code == 200, r2.text
        assert r2.json()["changed"] == []
        # A declared directory covers the figures inside it, so they are
        # not listed individually
        r3 = client.post(
            f"{stages_url}/paper/detect-inputs",
            headers=headers,
            json={
                "yaml": (
                    "kind: latex\nenvironment: tex\n"
                    "target_path: paper/paper.tex\n"
                    "inputs:\n  - paper/figures\n"
                )
            },
        )
        assert r3.status_code == 200, r3.text
        assert r3.json()["changed"] == ["paper/jfm.cls", "paper/upmath.sty"]
        # Removing defaults drops exactly the keys left at their default,
        # leaving the rest where they were
        r = client.post(
            f"{stages_url}/paper/remove-defaults",
            headers=headers,
            json={"yaml": as_written},
        )
        assert r.status_code == 200, r.text
        assert r.json()["changed"] == ["wdir", "iterate_over", "always_run"]
        assert list(ryaml.load(r.json()["yaml"])) == [
            "kind",
            "environment",
            "outputs",
            "target_path",
        ]
        # Saving writes what the user has, untouched apart from validation
        r = client.put(
            f"{stages_url}/paper",
            headers=headers,
            json={"yaml": detected_yaml, "message": "Declare the class file"},
        )
        assert r.status_code == 200, r.text
        written = ryaml.load((tmp_path / "calkit.yaml").read_text())
        saved = written["pipeline"]["stages"]["paper"]
        assert list(saved) == [
            "kind",
            "environment",
            "wdir",
            "iterate_over",
            "always_run",
            "outputs",
            "target_path",
            "inputs",
        ]
        assert saved["inputs"] == [
            "paper/figures/fig.pdf",
            "paper/jfm.cls",
            "paper/upmath.sty",
        ]
        # Bad YAML, an unknown kind, and a missing required field are all
        # rejected before anything is written
        for bad in [
            "kind: latex\n  bad indent: true\n",
            "kind: not-a-real-kind\nenvironment: tex\n",
            "kind: latex\nenvironment: tex\n",  # no target_path
        ]:
            r = client.put(
                f"{stages_url}/paper", headers=headers, json={"yaml": bad}
            )
            assert r.status_code == 422, f"{bad!r} -> {r.status_code}"
        # Detection is meaningless for a stage that isn't a document
        r = client.post(
            f"{stages_url}/paper/detect-inputs",
            headers=headers,
            json={
                "yaml": (
                    "kind: python-script\nenvironment: py\n"
                    "script_path: scripts/go.py\n"
                )
            },
        )
        assert r.status_code == 422, r.text
        # Neither wdir nor target_path may point outside the project, since
        # both come off the request body and are used to read files
        for escaping in [
            "kind: latex\nenvironment: tex\nwdir: ../..\n"
            "target_path: paper.tex\n",
            "kind: latex\nenvironment: tex\n"
            "target_path: ../../../etc/passwd\n",
        ]:
            r = client.post(
                f"{stages_url}/paper/detect-inputs",
                headers=headers,
                json={"yaml": escaping},
            )
            assert r.status_code == 422, f"{escaping!r} -> {r.status_code}"
        # A stage still using the legacy `slurm:` spelling keeps it: it is
        # renamed to `scheduler:` on load, so it isn't a default to drop, and
        # dropping it would delete the scheduler config outright
        r = client.post(
            f"{stages_url}/paper/remove-defaults",
            headers=headers,
            json={
                "yaml": (
                    "kind: shell-command\nenvironment: tex\n"
                    "command: echo hi\nwdir: null\n"
                    "slurm:\n  account: abc\n  time: '01:00:00'\n"
                )
            },
        )
        assert r.status_code == 200, r.text
        assert r.json()["changed"] == ["wdir"]
        assert "slurm" in ryaml.load(r.json()["yaml"])


def test_project_pipeline_edit(
    client: TestClient, db: Session, tmp_path
) -> None:
    # The whole pipeline can be replaced without disturbing the rest of
    # calkit.yaml.
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    url = f"/projects/{owner_name}/{project.name}/pipeline"
    fake_repo = _make_stage_repo(str(tmp_path))
    ck_info = {
        "pipeline": {
            "stages": {
                "plot": {
                    "kind": "python-script",
                    "environment": "py",
                    "script_path": "scripts/plot.py",
                }
            }
        },
        # Everything else in the file, which an edit here must leave alone
        "datasets": [{"path": "data/raw.csv", "title": "Raw"}],
        "questions": ["Does it work?"],
    }

    def fake_ck_info(*args, **kwargs) -> dict:
        return ck_info

    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=fake_ck_info,
        ),
        # Saving recompiles dvc.yaml from the whole project, which this
        # stand-in repo can't support; the compile has its own tests
        patch("app.api.routes.projects.core.calkit.pipeline.to_dvc"),
    ):
        # The page shows the `pipeline:` key and its body, so that is what
        # comes back, and a second stage is added by sending it whole
        edited = (
            "pipeline:\n"
            "  stages:\n"
            "    plot:\n"
            "      kind: python-script\n"
            "      environment: py\n"
            "      script_path: scripts/plot.py\n"
            "    # keep this comment\n"
            "    report:\n"
            "      kind: latex\n"
            "      environment: tex\n"
            "      target_path: paper/paper.tex\n"
        )
        r = client.put(
            url,
            headers=headers,
            json={"yaml": edited, "message": "Add report"},
        )
        assert r.status_code == 200, r.text
        written = ryaml.load((tmp_path / "calkit.yaml").read_text())
        assert list(written["pipeline"]["stages"]) == ["plot", "report"]
        # Nothing outside the pipeline was touched
        assert written["datasets"] == [
            {"path": "data/raw.csv", "title": "Raw"}
        ]
        assert written["questions"] == ["Does it work?"]
        # Comments survive the round trip, in the response and on disk
        assert "# keep this comment" in r.json()["yaml"]
        assert "# keep this comment" in (tmp_path / "calkit.yaml").read_text()
        # A body without the wrapper is what someone who deleted the
        # `pipeline:` line would send, so it means the same thing
        r = client.put(
            url,
            headers=headers,
            json={
                "yaml": (
                    "stages:\n"
                    "  plot:\n"
                    "    kind: python-script\n"
                    "    environment: py\n"
                    "    script_path: scripts/plot.py\n"
                )
            },
        )
        assert r.status_code == 200, r.text
        assert list(
            ryaml.load((tmp_path / "calkit.yaml").read_text())["pipeline"][
                "stages"
            ]
        ) == ["plot"]
        # Bad YAML, a non-mapping, an unknown kind, and a missing required
        # field are all rejected before anything is written
        for bad in [
            "pipeline:\n  stages:\n   bad indent: true\n",
            "- not a mapping\n",
            "stages:\n  plot:\n    kind: not-a-real-kind\n",
            "stages:\n  plot:\n    kind: latex\n    environment: tex\n",
        ]:
            r = client.put(url, headers=headers, json={"yaml": bad})
            assert r.status_code == 422, f"{bad!r} -> {r.status_code}"
        assert list(
            ryaml.load((tmp_path / "calkit.yaml").read_text())["pipeline"][
                "stages"
            ]
        ) == ["plot"]


def test_project_pipeline_edit_creates_one_where_there_was_none(
    client: TestClient, db: Session, tmp_path
) -> None:
    # A project gets its first pipeline from the same editor.
    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    url = f"/projects/{owner_name}/{project.name}/pipeline"
    fake_repo = _make_stage_repo(str(tmp_path))
    # No pipeline key, and other things in the file that must survive
    ck_info = {"questions": ["Does it work?"]}

    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.get_ck_info_from_repo",
            side_effect=lambda *a, **k: ck_info,
        ),
        patch("app.api.routes.projects.core.calkit.pipeline.to_dvc"),
    ):
        # The empty shape the editor opens on saves as-is, so someone can
        # commit the key and fill it in from there
        r = client.put(
            url, headers=headers, json={"yaml": "pipeline:\n  stages: {}\n"}
        )
        assert r.status_code == 200, r.text
        written = ryaml.load((tmp_path / "calkit.yaml").read_text())
        assert written["pipeline"] == {"stages": {}}
        assert written["questions"] == ["Does it work?"]
        # Emptying the editor means an empty pipeline, not a broken one:
        # a cleared pane, a bare key, and a bare `stages:` all save
        for emptied in ["", "   \n", "pipeline:\n", "pipeline:\n  stages:\n"]:
            r = client.put(url, headers=headers, json={"yaml": emptied})
            assert r.status_code == 200, f"{emptied!r} -> {r.text}"
            written = ryaml.load((tmp_path / "calkit.yaml").read_text())
            assert written["pipeline"] in ({}, {"stages": {}}), emptied
            assert written["questions"] == ["Does it work?"]
        r = client.put(
            url,
            headers=headers,
            json={
                "yaml": (
                    "pipeline:\n"
                    "  stages:\n"
                    "    plot:\n"
                    "      kind: python-script\n"
                    "      environment: py\n"
                    "      script_path: scripts/plot.py\n"
                )
            },
        )
        assert r.status_code == 200, r.text
        written = ryaml.load((tmp_path / "calkit.yaml").read_text())
        assert list(written["pipeline"]["stages"]) == ["plot"]


def test_resolve_project_template(client: TestClient, db: Session) -> None:
    # A template doesn't have to be hosted by the hub using it.
    from app.api.routes.projects.core import _resolve_project_template

    project, _ = _make_owner_with_project(db, client)
    owner = project.owner_account.user
    # A template this hub hosts is preferred: being a project here is what
    # lets its outputs be copied into the new project's storage
    found, url, subdir = _resolve_project_template(
        session=db,
        current_user=owner,
        template=f"{project.owner_account.name}/{project.name}",
    )
    assert found is not None and found.id == project.id
    assert url == project.git_repo_url
    assert subdir is None
    # One this hub has never heard of still works if the package knows it:
    # it lives on its own hub and its repo is readable from anywhere, which
    # is what makes the built-in templates usable from a dev instance
    assert (
        db.exec(
            select(Project)
            .join(Account, Account.id == Project.owner_account_id)  # type: ignore
            .where(Account.name == "calkit")
            .where(Project.name == "example-r")
        ).first()
        is None
    ), "this test means nothing if the hub happens to host the template"
    found, url, subdir = _resolve_project_template(
        session=db, current_user=owner, template="calkit/example-r"
    )
    assert found is None
    assert url == "https://github.com/calkit/example-r"
    assert subdir is None
    # One kept in a folder of its repo, among others, says which
    found, url, subdir = _resolve_project_template(
        session=db, current_user=owner, template="calkit/example-quarto"
    )
    assert (found, url, subdir) == (
        None,
        "https://github.com/calkit/calkit",
        "examples/quarto",
    )
    # Neither hosted nor known is a 404 that names the template, since it
    # came off a list this hub offered
    with pytest.raises(HTTPException) as exc:
        _resolve_project_template(
            session=db, current_user=owner, template="nobody/nothing"
        )
    assert exc.value.status_code == 404
    assert "nobody/nothing" in str(exc.value.detail)
    # A name that isn't owner/project can't be either
    with pytest.raises(HTTPException) as exc:
        _resolve_project_template(
            session=db, current_user=owner, template="just-a-name"
        )
    assert exc.value.status_code == 422


def test_normalize_artifact_file_path_rejects_out_of_repo_paths() -> None:
    # A declared path is joined onto the repo's working dir and written to,
    # so anything that could resolve outside the project is refused
    assert (
        _normalize_artifact_file_path("./paper/main.pdf") == "paper/main.pdf"
    )
    assert (
        _normalize_artifact_file_path("figures//plot.png")
        == "figures/plot.png"
    )
    assert _normalize_artifact_file_path("paper/../figures/plot.png") == (
        "figures/plot.png"
    )
    for path in ["", ".", "./", "/tmp/x", "../../etc/passwd", "paper/../.."]:
        with pytest.raises(HTTPException) as exc_info:
            _normalize_artifact_file_path(path)
        assert exc_info.value.status_code == 400, path


def test_get_project_apps(client: TestClient) -> None:
    fake_project = SimpleNamespace(path=None)
    ck_info = {
        "apps": {
            "naca0012": {
                "kind": "static-html",
                "path": "app/index.html",
                "title": "NACA 0012 explorer",
                "stage": "build-app",
            },
            # A kind we don't serve shouldn't hide the ones we do
            "other": {"kind": "something-else", "path": "x/index.html"},
        }
    }
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=SimpleNamespace(),
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value=ck_info,
        ),
    ):
        response = client.get("/projects/test-owner/test-project/apps")
    assert response.status_code == 200
    apps = {a["name"]: a for a in response.json()}
    assert list(apps) == ["naca0012"]
    # The URL is ours and derived, never read from calkit.yaml
    assert apps["naca0012"]["url"] == (
        "/projects/test-owner/test-project/apps/naca0012/serve/"
    )
    assert apps["naca0012"]["path"] == "app/index.html"
    assert apps["naca0012"]["stage"] == "build-app"
    # The old singular key named a URL hosted elsewhere for us to embed,
    # which we no longer do, so it yields nothing
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=SimpleNamespace(),
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={"app": {"url": "https://old.hf.space"}},
        ),
    ):
        response = client.get("/projects/test-owner/test-project/apps")
    assert response.status_code == 200
    assert response.json() == []
    # A project with no apps returns an empty list rather than erroring
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=SimpleNamespace(),
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={},
        ),
    ):
        response = client.get("/projects/test-owner/test-project/apps")
    assert response.status_code == 200
    assert response.json() == []


def test_get_project_apps_skips_unusable_paths(client: TestClient) -> None:
    fake_project = SimpleNamespace(path=None)
    ck_info = {
        "apps": {
            # The declared path becomes a serving root that file reads join
            # onto, so one that escapes the project is dropped rather than
            # served, and doesn't take the valid apps with it
            "escape": {"path": "../../../etc/passwd.html"},
            "absolute": {"path": "/etc/passwd.html"},
            "not-html": {"path": "app/data.csv"},
            "no-path": {"title": "Nothing to serve"},
            "good": {"path": "./app/index.html"},
        }
    }
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=SimpleNamespace(),
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value=ck_info,
        ),
    ):
        response = client.get("/projects/test-owner/test-project/apps")
    assert response.status_code == 200
    apps = response.json()
    assert [a["name"] for a in apps] == ["good"]
    # Declared paths come back normalized, the way they're keyed everywhere
    assert apps[0]["path"] == "app/index.html"


def test_serve_project_app_file(client: TestClient) -> None:
    ck_info = {"apps": {"myapp": {"path": "app/index.html"}}}
    base = "/projects/test-owner/test-project"

    def get(path: str, is_public: bool = True):
        with (
            patch(
                "app.api.routes.projects.core.app.projects.get_project",
                return_value=SimpleNamespace(is_public=is_public),
            ),
            patch(
                "app.api.routes.projects.core.get_repo",
                return_value=SimpleNamespace(),
            ),
            patch(
                "app.api.routes.projects.core.app.projects."
                "get_ck_info_for_ref",
                return_value=ck_info,
            ),
            patch(
                "app.api.routes.projects.core.app.projects.read_app_file",
                side_effect=lambda **kwargs: (
                    f"bytes:{kwargs['rel_path']}".encode()
                ),
            ) as mock_read,
        ):
            return client.get(path, follow_redirects=False), mock_read

    # No path serves the declared entrypoint, out of its own directory
    response, mock_read = get(f"{base}/apps/myapp/serve")
    assert response.status_code == 200
    assert response.content == b"bytes:index.html"
    assert mock_read.call_args.kwargs["dir_path"] == "app"
    assert response.headers["content-type"].startswith("text/html")
    # Project-supplied bytes, so the browser doesn't get to second-guess the
    # type, and a public project's app is cacheable by anyone
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["cache-control"] == "public, max-age=300"
    # An asset resolves relative to the entrypoint's directory, and WASM has
    # to be typed exactly or the browser won't stream-compile it
    response, _ = get(f"{base}/apps/myapp/serve/assets/pyodide.wasm")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/wasm"
    # Access is gated on a read check, so a shared cache must not hold a
    # private project's app and hand it to somebody we'd have refused
    response, _ = get(f"{base}/apps/myapp/serve", is_public=False)
    assert response.headers["cache-control"] == "private, max-age=300"
    # A pinned commit can never change what it returns
    sha = "0" * 40
    response, _ = get(f"{base}/apps/myapp/{sha}/serve/index.html")
    assert response.status_code == 200
    assert response.headers["cache-control"] == (
        "public, max-age=31536000, immutable"
    )
    # Nothing may climb out of the app's directory
    for bad in ["../../../etc/passwd", "assets/../../../etc/passwd"]:
        response, _ = get(f"{base}/apps/myapp/serve/{bad}")
        assert response.status_code == 404, bad
    # An app that isn't declared isn't served
    response, _ = get(f"{base}/apps/nope/serve")
    assert response.status_code == 404


def test_get_project_notebooks_finds_marimo_notebook(
    client: TestClient, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import git

    import app.projects

    monkeypatch.setattr(
        app.projects, "expand_dvc_lock_outs", lambda *a, **k: {}
    )
    repo_dir = tmp_path / "repo"
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    # The shape petebachant/nacafoil-openfoam uses: a marimo notebook named
    # only by the pipeline, with no `notebooks` section
    (repo_dir / "calkit.yaml").write_text(
        "pipeline:\n"
        "  stages:\n"
        "    app:\n"
        "      kind: marimo-html-wasm\n"
        "      environment: py\n"
        "      notebook_path: notebook.py\n"
        "      output_dir: app\n"
        "apps:\n"
        "  naca0012:\n"
        "    kind: static-html\n"
        "    path: app/index.html\n"
        "    stage: app\n"
    )
    (repo_dir / "notebook.py").write_text(
        'import marimo\n__generated_with = "0.19.4"\napp = marimo.App()\n'
    )
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Add marimo notebook"])
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=SimpleNamespace(
                former_locations=[],
                path=None,
                owner_account_name="test-owner",
                address="test-project",
                name="test-project",
                is_public=True,
                file_locks=[],
            ),
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=repo,
        ),
    ):
        response = client.get("/projects/test-owner/test-project/notebooks")
    assert response.status_code == 200
    notebooks = response.json()
    # A .py notebook can't be found by scanning for the .ipynb extension, so
    # naming it in a stage has to be enough
    assert [nb["path"] for nb in notebooks] == ["notebook.py"]
    nb = notebooks[0]
    assert nb["stage"] == "app"
    assert nb["app"] == "naca0012"
    # There's no executed copy of a marimo notebook, so its source is shown
    assert nb["output_format"] == "source"
    assert "marimo.App()" in base64.b64decode(nb["content"]).decode()


def test_get_project_notebooks_respects_ref(
    client: TestClient, tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import git

    import app.projects

    monkeypatch.setattr(
        app.projects, "expand_dvc_lock_outs", lambda *a, **k: {}
    )
    repo_dir = tmp_path / "repo"
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    (repo_dir / "calkit.yaml").write_text("questions:\n  - Why?\n")
    (repo_dir / "first.ipynb").write_text('{"cells": [], "nbformat": 4}')
    repo.git.add(["-A"])
    repo.git.commit(["-m", "First notebook"])
    first_sha = repo.head.commit.hexsha
    # Leave the checkout on a branch that has a second notebook, so the
    # working tree disagrees with the ref being requested
    repo.git.checkout(["-b", "other"])
    (repo_dir / "second.ipynb").write_text('{"cells": [], "nbformat": 4}')
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Second notebook"])

    def get(ref: str | None):
        with (
            patch(
                "app.api.routes.projects.core.app.projects.get_project",
                return_value=SimpleNamespace(
                    former_locations=[],
                    path=None,
                    owner_account_name="test-owner",
                    address="test-project",
                    name="test-project",
                    is_public=True,
                    file_locks=[],
                ),
            ),
            patch("app.api.routes.projects.core.get_repo", return_value=repo),
        ):
            url = "/projects/test-owner/test-project/notebooks"
            return client.get(url, params={"ref": ref} if ref else None)

    # Undeclared notebooks are scanned from the requested ref, not from
    # whatever branch the cached clone happens to be sitting on
    response = get(first_sha)
    assert response.status_code == 200
    assert [nb["path"] for nb in response.json()] == ["first.ipynb"]
    # With no ref, the checkout is the right thing to read
    response = get(None)
    assert response.status_code == 200
    assert sorted(nb["path"] for nb in response.json()) == [
        "first.ipynb",
        "second.ipynb",
    ]


def test_get_project_tables_declares_detects_and_resolves(
    client: TestClient,
) -> None:
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        id="00000000-0000-0000-0000-000000000003",
        owner_account_name="test-owner",
        address="test-project",
        name="test-project",
        file_locks=[],
    )
    ck_info = {
        "tables": [
            {
                "path": "results/top-kernels.csv",
                "title": "Top kernels",
                "description": "Per-kernel aggregates.",
            },
            {"title": "no path, skipped"},
        ],
        "questions": [
            {
                "question": "Did it get faster?",
                "evidence": [
                    {"kind": "table", "path": "data/cited.csv"},
                    {"kind": "figure", "path": "figures/x.png"},
                ],
            }
        ],
    }
    detected_paths = [
        "tables/sample-sizes.csv",
        "tables/deep/nested/counts.tsv",
        "results/events.jsonl",
        "table/one.ndjson",
        "tables/summary.tex",  # a bare tabular fragment
        "tables/standalone.tex",  # one table in its own standalone document
        "data/output.csv",  # data, not just outputs, can be a table
        "data/events.parquet",
        "results/runs.h5",
    ]
    ignored_paths = [
        # A subfolder of data is a collection of raw files, not tables
        "data/github/repo-1.csv",
        "scripts/output.csv",  # not under a tables, results, or data directory
        "data/notes.tex",  # TeX only counts in a tables or results directory
        "tables/notes.md",  # not a tabular format
        ".tables/hidden.csv",  # hidden directory
        "tables/notes.tex",  # TeX with no tabular environment
        "tables/float.tex",  # a table float holding no tabular
        "results/paper.tex",  # a whole document that contains a table
        "paper/main.tex",  # TeX outside a tables or results directory
    ]
    # What a .tex file holds is what decides whether it's a table: a bare
    # tabular fragment or a standalone-class document is one, a paper that
    # happens to contain a table is not.
    tabular = "\\begin{tabular}{ll}a & b \\\\\\end{tabular}"
    tex_by_path = {
        "tables/summary.tex": tabular,
        "tables/standalone.tex": (
            "\\documentclass[border=2pt]{standalone}\n"
            f"\\begin{{document}}\n{tabular}\n\\end{{document}}"
        ),
        "tables/float.tex": "\\begin{table}\\includegraphics{p.pdf}"
        "\\end{table}",
        "results/paper.tex": (
            "\\documentclass{article}\n"
            f"\\begin{{document}}\n\\section{{Results}}\n{tabular}\n"
            "\\end{document}"
        ),
    }

    def _blob(path: str) -> SimpleNamespace:
        tex = tex_by_path.get(path, "\\section{Results}")
        return SimpleNamespace(
            type="blob",
            path=path,
            size=len(tex),
            data_stream=SimpleNamespace(read=lambda: tex.encode()),
        )

    blobs = [_blob(p) for p in detected_paths + ignored_paths]
    fake_commit = SimpleNamespace(
        tree=SimpleNamespace(traverse=lambda: iter(blobs))
    )
    fake_repo = SimpleNamespace(
        commit=lambda _ref: fake_commit,
        head=SimpleNamespace(commit=fake_commit),
    )
    fake_contents = ContentsItem(
        name="t.csv",
        path="t.csv",
        type="file",
        size=1,
        in_repo=True,
        content="Y29sCjEK",
        url=None,
        storage="git",
    )
    url = "/projects/test-owner/test-project/tables"
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch(
            "app.api.routes.projects.core.get_repo",
            return_value=fake_repo,
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value=ck_info,
        ),
        patch(
            "app.api.routes.projects.core.get_repo_tree_for_ref",
            return_value=SimpleNamespace(is_file=lambda path: False),
        ),
        patch(
            "app.api.routes.projects.core.app.projects"
            ".get_ck_info_and_dvc_outs_from_tree",
            return_value=CkInfoAndOuts(
                {}, {"results/dvc-tracked.csv": {"type": "file"}}, {}, {}
            ),
        ),
        patch(
            "app.api.routes.projects.core.app.projects.get_contents_from_tree",
            return_value=fake_contents,
        ) as mock_contents,
    ):
        response = client.get(url)
        resolved_calls = mock_contents.call_count
        mock_contents.reset_mock()
        metadata_only = client.get(f"{url}?include_content=false")
        assert mock_contents.call_count == 0
    assert response.status_code == 200, response.text
    tables = response.json()
    paths = [tbl["path"] for tbl in tables]
    # The tables somebody described lead, then ones only cited as evidence,
    # then auto-detected ones, so the listing opens on the annotated tables
    assert paths[0] == "results/top-kernels.csv"
    assert paths[1] == "data/cited.csv"
    assert tables[0]["description"] == "Per-kernel aggregates."
    # A table cited by a question but never declared still gets a readable
    # title rather than rendering as nothing
    assert tables[1]["title"]
    for path in detected_paths + ["results/dvc-tracked.csv"]:
        assert path in paths, f"Expected {path!r} to be detected"
    for path in ignored_paths:
        assert path not in paths, f"Expected {path!r} to be ignored"
    # Nothing is listed twice, however many ways it was found
    assert len(paths) == len(set(paths))
    # Binary tables are read by the dataset viewer, not inlined as text
    binary = {"data/events.parquet", "results/runs.h5"}
    for tbl in tables:
        expected = None if tbl["path"] in binary else "Y29sCjEK"
        assert tbl["content"] == expected, tbl["path"]
    assert resolved_calls == len(paths)
    # Metadata-only listings cover the same tables without touching storage
    assert [tbl["path"] for tbl in metadata_only.json()] == paths
    assert all(tbl["content"] is None for tbl in metadata_only.json())


def test_build_question_evidence_keyed_results_and_tables() -> None:
    from app.api.routes.projects.core import (
        _build_question_evidence,
        _EvidenceLookups,
    )
    from app.models.core import Result

    # Two results share a file, told apart only by their keys
    mean = Result(
        path="results/summary.json", title="Mean", key="metrics.mean"
    )
    table = Result(path="tables/t.csv", title="Sample sizes")
    evidence_ck = [
        # A key nobody declared: better to resolve nothing than to show this
        # value under an unrelated result's title
        {
            "kind": "result",
            "path": "results/summary.json",
            "key": "metrics.p95",
        },
        # Table evidence resolves against the same map, which is why that map
        # has to be built whenever table evidence is present
        {"kind": "table", "path": "tables/t.csv"},
    ]
    with patch(
        "app.api.routes.projects.core.app.projects.get_contents_from_repo",
        return_value=None,
    ):
        evidence = _build_question_evidence(
            project=SimpleNamespace(),
            repo=SimpleNamespace(),
            ref=None,
            evidence_ck=evidence_ck,
            lookups_by_ref={
                None: _EvidenceLookups(
                    figures_by_path={},
                    results_by_path={(mean.path, mean.key): mean},
                    tables_by_path={table.path: table},
                    publications_by_path={},
                    dvc_lock={},
                    stage_statuses={},
                    frozen_stages=set(),
                )
            },
            result_value_cache={},
            current_user=None,
        )
    assert evidence[0].result is None
    assert evidence[1].kind == "table"
    assert evidence[1].result is not None
    assert evidence[1].result.title == "Sample sizes"


def test_declared_tables_reach_the_evidence_lookup() -> None:
    from app.api.routes.projects.core import _build_declared_tables

    # A declared table is not something _build_results knows about, and a
    # tables directory is not auto-detected as results either, so without
    # this its title and description never reach the reader
    ck_info = {
        "tables": [
            {
                "path": "tables/sample-sizes.csv",
                "title": "Sample sizes",
                "description": "How many runs per case.",
            },
            {"path": "tables/untitled.csv"},
            {"title": "no path, skipped"},
            "not-a-dict",
        ]
    }
    with patch(
        "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
        return_value=ck_info,
    ):
        tables = _build_declared_tables(
            project=SimpleNamespace(), repo=SimpleNamespace(), ref=None
        )
    assert [t.path for t in tables] == [
        "tables/sample-sizes.csv",
        "tables/untitled.csv",
    ]
    assert tables[0].title == "Sample sizes"
    assert tables[0].description == "How many runs per case."
    # One without a title still gets a readable one from its path, rather
    # than rendering as nothing
    assert tables[1].title


def test_a_table_and_a_result_at_one_path_stay_distinct() -> None:
    from app.api.routes.projects.core import (
        _build_question_evidence,
        _EvidenceLookups,
    )
    from app.models.core import Result

    # A project can declare both at one path. They are different things
    # with different titles, so neither may decide what the other is
    # called -- which is what one shared lookup would do.
    result = Result(path="shared.csv", title="Summary statistic")
    table = Result(path="shared.csv", title="Sample sizes")
    evidence_ck = [
        {"kind": "result", "path": "shared.csv"},
        {"kind": "table", "path": "shared.csv"},
    ]
    with patch(
        "app.api.routes.projects.core.app.projects.get_contents_from_repo",
        return_value=None,
    ):
        evidence = _build_question_evidence(
            project=SimpleNamespace(),
            repo=SimpleNamespace(),
            ref=None,
            evidence_ck=evidence_ck,
            lookups_by_ref={
                None: _EvidenceLookups(
                    figures_by_path={},
                    results_by_path={(result.path, None): result},
                    tables_by_path={table.path: table},
                    publications_by_path={},
                    dvc_lock={},
                    stage_statuses={},
                    frozen_stages=set(),
                )
            },
            result_value_cache={},
            current_user=None,
        )
    assert evidence[0].result is not None
    assert evidence[0].result.title == "Summary statistic"
    assert evidence[1].result is not None
    assert evidence[1].result.title == "Sample sizes"


def test_evidence_citing_an_undeclared_key_resolves_to_nothing() -> None:
    from app.api.routes.projects.core import (
        _build_question_evidence,
        _EvidenceLookups,
    )
    from app.models.core import Result

    # A result is identified by (path, key). Falling back to the whole-file
    # result would put its title on a value it says nothing about.
    whole = Result(path="results/summary.json", title="Whole file")
    with patch(
        "app.api.routes.projects.core.app.projects.get_contents_from_repo",
        return_value=None,
    ):
        evidence = _build_question_evidence(
            project=SimpleNamespace(),
            repo=SimpleNamespace(),
            ref=None,
            evidence_ck=[
                {
                    "kind": "result",
                    "path": "results/summary.json",
                    "key": "metrics.p95",
                }
            ],
            lookups_by_ref={
                None: _EvidenceLookups(
                    figures_by_path={},
                    results_by_path={(whole.path, None): whole},
                    tables_by_path={},
                    publications_by_path={},
                    dvc_lock={},
                    stage_statuses={},
                    frozen_stages=set(),
                )
            },
            result_value_cache={},
            current_user=None,
        )
    assert evidence[0].result is None


def test_evidence_resolves_at_its_own_git_ref() -> None:
    import base64
    import json

    from app.api.routes.projects.core import (
        _build_question_evidence,
        _EvidenceLookups,
    )
    from app.models.core import ContentsItem, Figure, Result

    # The same paths exist at both refs and mean different things there, so
    # an entry naming a ref must resolve against that ref's artifacts and
    # not against the ones for the ref being browsed.
    here_fig = Figure(path="figures/x.png", title="X now")
    there_fig = Figure(path="figures/x.png", title="X at v1")
    here_res = Result(path="results/summary.json", title="Now", key="mean")
    there_res = Result(path="results/summary.json", title="At v1", key="mean")
    evidence_ck = [
        {"kind": "figure", "path": "figures/x.png"},
        {"kind": "figure", "path": "figures/x.png", "git_ref": "v1.0"},
        {"kind": "result", "path": "results/summary.json", "key": "mean"},
        {
            "kind": "result",
            "path": "results/summary.json",
            "key": "mean",
            "git_ref": "v1.0",
        },
        # A ref nothing could be built for: the entry still comes back, with
        # its git_ref intact, just unresolved.
        {"kind": "figure", "path": "figures/x.png", "git_ref": "gone"},
    ]
    values = {None: 2.0, "v1.0": 1.0}

    def fake_contents(project, repo, path, ref, **kwargs):
        return ContentsItem(
            name="summary.json",
            path=path,
            type="file",
            size=1,
            in_repo=True,
            content=base64.b64encode(
                json.dumps({"mean": values[ref]}).encode()
            ).decode(),
            url=None,
            storage="git",
        )

    with patch(
        "app.api.routes.projects.core.app.projects.get_contents_from_repo",
        side_effect=fake_contents,
    ):
        evidence = _build_question_evidence(
            project=SimpleNamespace(),
            repo=SimpleNamespace(),
            ref=None,
            evidence_ck=evidence_ck,
            lookups_by_ref={
                None: _EvidenceLookups(
                    figures_by_path={here_fig.path: here_fig},
                    results_by_path={(here_res.path, "mean"): here_res},
                    tables_by_path={},
                    publications_by_path={},
                    dvc_lock={},
                    stage_statuses={},
                    frozen_stages=set(),
                ),
                "v1.0": _EvidenceLookups(
                    figures_by_path={there_fig.path: there_fig},
                    results_by_path={(there_res.path, "mean"): there_res},
                    tables_by_path={},
                    publications_by_path={},
                    dvc_lock={},
                    stage_statuses={},
                    frozen_stages=set(),
                ),
            },
            result_value_cache={},
            current_user=None,
        )
    assert evidence[0].git_ref is None
    assert evidence[0].figure is not None
    assert evidence[0].figure.title == "X now"
    assert evidence[1].git_ref == "v1.0"
    assert evidence[1].figure is not None
    assert evidence[1].figure.title == "X at v1"
    assert evidence[2].result is not None
    assert evidence[2].result.title == "Now"
    # The value is read from the file at the entry's own ref, and the cache
    # is keyed by ref, so one ref's value can't be served for the other's.
    assert evidence[2].value == "2.0"
    assert evidence[3].result is not None
    assert evidence[3].result.title == "At v1"
    assert evidence[3].value == "1.0"
    assert evidence[4].git_ref == "gone"
    assert evidence[4].figure is None


def test_evidence_git_ref_round_trips_through_calkit_yaml() -> None:
    from app.api.routes.projects.core import _apply_question_update
    from app.models.core import QuestionEvidencePost, QuestionPut

    req = QuestionPut(
        question="q?",
        evidence=[
            QuestionEvidencePost(
                kind="figure", path="figures/x.png", git_ref="v1.0"
            ),
            QuestionEvidencePost(kind="table", path="tables/t.csv"),
        ],
    )
    out = _apply_question_update("q?", req)
    assert isinstance(out, dict)
    assert out["evidence"] == [
        {"kind": "figure", "path": "figures/x.png", "git_ref": "v1.0"},
        # Nothing written for an entry that names no ref, so calkit.yaml
        # stays as clean as it was.
        {"kind": "table", "path": "tables/t.csv"},
    ]


def test_question_evidence_values_documents_and_publications() -> None:
    import base64
    import json

    from app.api.routes.projects.core import (
        _build_question_evidence,
        _evidence_values,
        _EvidenceLookups,
    )
    from app.models.core import ContentsItem, Publication

    declared = Publication(path="paper/main.pdf", title="The paper")
    evidence_ck = [
        # The kind calkit recommends for one value, named for the templates
        {
            "kind": "value",
            "path": "results/summary.json",
            "key": "stats.mean",
            "name": "mean",
        },
        # A section YAML reads as a number is still a section
        {"kind": "document", "path": "docs/notes.md", "section": 4.2},
        {"kind": "document", "path": "docs/gone.md"},
        # Undeclared but there: calkit doesn't require declaring it
        {"kind": "publication", "path": "docs/draft.md", "section": "2b-i"},
        {"kind": "publication", "path": "docs/nowhere.md"},
        {"kind": "publication", "path": "paper/main.pdf", "label": "sec:x"},
        # A value with no key names no number, so there's nothing to show
        {"kind": "value", "path": "results/summary.json"},
        # Several values from one file on one card, each by name
        {
            "kind": "result",
            "path": "results/summary.json",
            # Keys resolve as the CLI reads them, dots in names and all
            "values": {
                "avg": "stats.mean",
                "total": "stats.n",
                "failed": "sweep.back_off_1.50_k.failed",
            },
        },
        {
            "kind": "result",
            "path": "results/summary.json",
            "values": {"avg2": "stats.mean", "gone": "stats.nope"},
        },
        # With no kind, a key or values still makes it a result
        {"path": "results/summary.json", "key": "stats.n"},
        {
            "kind": None,
            "path": "results/summary.json",
            "values": {"n": "stats.n"},
        },
        # Otherwise it's a plain file, at some lines or none
        {"path": "logs/run.log", "lines": 8, "explanation": "It says so."},
        {"kind": None, "path": "logs/run.log", "lines": " 8 - 12"},
        {"path": "logs/gone.log"},
    ]

    def fake_contents(project, repo, path, ref, **kwargs):
        return ContentsItem(
            name="summary.json",
            path=path,
            type="file",
            size=1,
            in_repo=True,
            content=base64.b64encode(
                json.dumps(
                    {
                        "stats": {"mean": 2.5, "n": 40},
                        "sweep": {"back_off_1.50_k": {"failed": 13}},
                    }
                ).encode()
            ).decode(),
            url=None,
            storage="git",
        )

    with patch(
        "app.api.routes.projects.core.app.projects.get_contents_from_repo",
        side_effect=fake_contents,
    ):
        evidence = _build_question_evidence(
            project=SimpleNamespace(),
            repo=SimpleNamespace(),
            ref=None,
            evidence_ck=evidence_ck,
            lookups_by_ref={
                None: _EvidenceLookups(
                    figures_by_path={},
                    results_by_path={},
                    tables_by_path={},
                    publications_by_path={declared.path: declared},
                    dvc_lock={},
                    stage_statuses={},
                    frozen_stages=set(),
                    present_paths={
                        "docs/notes.md",
                        "docs/draft.md",
                        "logs/run.log",
                    },
                )
            },
            result_value_cache={},
            current_user=None,
        )
        template_values = _evidence_values(
            project=SimpleNamespace(),
            repo=SimpleNamespace(),
            ref=None,
            evidence_ck=evidence_ck,
            cache={},
            current_user=None,
        )
    # The templates see every named value, typed as the file holds them
    assert template_values == {
        "mean": 2.5,
        "avg": 2.5,
        "total": 40,
        "failed": 13,
        "avg2": 2.5,
        "stats.n": 40,
        "n": 40,
    }
    assert [ev.kind for ev in evidence] == [
        "value",
        "document",
        "document",
        "publication",
        "publication",
        "publication",
        "value",
        "result",
        "result",
        "result",
        "result",
        None,
        None,
        None,
    ]
    assert evidence[0].value == "2.5"
    assert evidence[0].name == "mean"
    assert evidence[0].stale_reason is None
    assert evidence[1].section == "4.2"
    assert evidence[1].stale_reason is None
    assert evidence[2].stale_reason == "missing"
    assert evidence[3].publication is None
    assert evidence[3].section == "2b-i"
    assert evidence[3].stale_reason is None
    assert evidence[4].stale_reason == "missing"
    assert evidence[5].publication == declared
    assert evidence[5].label == "sec:x"
    assert evidence[5].stale_reason is None
    assert evidence[6].stale_reason == "missing"
    assert [(v.name, v.key, v.value) for v in evidence[7].values or []] == [
        ("avg", "stats.mean", "2.5"),
        ("total", "stats.n", "40"),
        ("failed", "sweep.back_off_1.50_k.failed", "13"),
    ]
    assert evidence[7].stale_reason is None
    # One value that can't be read is enough to call the card missing
    assert [v.value for v in evidence[8].values or []] == ["2.5", None]
    assert evidence[8].stale_reason == "missing"
    assert evidence[9].value == "40"
    assert [(v.name, v.value) for v in evidence[10].values or []] == [
        ("n", "40")
    ]
    assert (evidence[11].path, evidence[11].lines) == ("logs/run.log", "8")
    assert evidence[11].explanation == "It says so."
    assert evidence[11].stale_reason is None
    assert evidence[12].lines == "8-12"
    assert evidence[12].stale_reason is None
    assert evidence[13].lines is None
    assert evidence[13].stale_reason == "missing"


def test_cited_paths_are_present_by_tree_or_dvc_manifest() -> None:
    from app.api.routes.projects.core import (
        _get_present_paths,
        _get_project_path,
    )

    # dvc.lock's paths are relative to each stage's wdir, matrix or not
    stage_wdirs = {"trace": "results", "plot": ""}
    assert _get_project_path("trace", "trace/a.md", stage_wdirs) == (
        "results/trace/a.md"
    )
    assert _get_project_path("trace@1", "trace", stage_wdirs) == (
        "results/trace"
    )
    assert _get_project_path("plot", "figures/a.png", stage_wdirs) == (
        "figures/a.png"
    )
    assert _get_project_path("gone", "x.txt", stage_wdirs) == "x.txt"
    # Expanded outs, keyed as dvc.lock writes them, with what the
    # directory's manifest lists
    dvc_lock_outs = {
        "trace": {"type": "dir", "stage": "trace"},
        "trace/run-1": {"type": "dir", "stage": "trace"},
        "trace/run-1/RESULTS.md": {"type": "file", "stage": "trace"},
        "figures/a.png": {"type": "file", "stage": "plot"},
    }
    tree = SimpleNamespace(
        is_file=lambda p: p in {"notes/log.txt", "data/raw.csv.dvc"}
    )
    cited = {
        "results/trace/run-1/RESULTS.md",
        # Inside the directory, but not in its manifest
        "results/trace/run-1/typo.md",
        # As dvc.lock spells it, which isn't where it is
        "trace/run-1/RESULTS.md",
        "figures/a.png",
        "notes/log.txt",
        "data/raw.csv",
        "notes/gone.txt",
    }
    assert _get_present_paths(cited, tree, dvc_lock_outs, stage_wdirs) == {
        "results/trace/run-1/RESULTS.md",
        "figures/a.png",
        "notes/log.txt",
        "data/raw.csv",
    }


def test_saving_a_question_keeps_names_sections_and_labels() -> None:
    from app.api.routes.projects.core import _apply_question_update
    from app.models.core import QuestionEvidencePost, QuestionPut

    # A template names its value, so an edit that dropped the name would
    # leave the answer rendering a raw placeholder
    req = QuestionPut(
        question="q?",
        answer="About {mean:.1f}.",
        evidence=[
            QuestionEvidencePost(
                kind="value",
                path="results/summary.json",
                key="stats.mean",
                name="mean",
            ),
            QuestionEvidencePost(
                kind="document", path="docs/notes.md", section="4.2"
            ),
            QuestionEvidencePost(
                kind="publication",
                path="paper/main.pdf",
                section="3",
                label="sec:results",
                git_ref="v1.0",
            ),
            # Fields a kind doesn't carry aren't written for it
            QuestionEvidencePost(
                kind="figure", path="figures/x.png", name="x", section="1"
            ),
            # A result's values survive an edit, and replace any key
            QuestionEvidencePost(
                kind="result",
                path="results/summary.json",
                key="stats.mean",
                values={"avg": "stats.mean", "total": "stats.n"},
            ),
            # A plain file has no kind to write, and keeps its lines
            QuestionEvidencePost(
                kind=None, path="logs/run.log", lines=" 8 ", key="x"
            ),
            QuestionEvidencePost(kind=None, path="logs/run.log", lines="8-12"),
            QuestionEvidencePost(kind=None, path="logs/run.log"),
        ],
    )
    out = _apply_question_update("q?", req)
    assert isinstance(out, dict)
    assert out["evidence"] == [
        {
            "kind": "value",
            "path": "results/summary.json",
            "key": "stats.mean",
            "name": "mean",
        },
        {"kind": "document", "path": "docs/notes.md", "section": "4.2"},
        {
            "kind": "publication",
            "path": "paper/main.pdf",
            "section": "3",
            "label": "sec:results",
            "git_ref": "v1.0",
        },
        {"kind": "figure", "path": "figures/x.png"},
        {
            "kind": "result",
            "path": "results/summary.json",
            "values": {"avg": "stats.mean", "total": "stats.n"},
        },
        {"path": "logs/run.log", "lines": 8},
        {"path": "logs/run.log", "lines": "8-12"},
        {"path": "logs/run.log"},
    ]
    # Lines that aren't a line or a range are refused
    for lines in ("eight", "12-8", "0"):
        bad = QuestionPut(
            question="q?",
            evidence=[
                QuestionEvidencePost(
                    kind=None, path="logs/run.log", lines=lines
                )
            ],
        )
        with pytest.raises(HTTPException) as exc_info:
            _apply_question_update("q?", bad)
        assert exc_info.value.status_code == 422


def test_delete_project_question(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    base = f"/projects/{project.owner_account.name}/{project.name}"
    fake_repo = _make_fake_repo(str(tmp_path))

    def delete(number: int, questions: list):
        ck_info = {"name": project.name, "questions": questions}
        with (
            patch(
                "app.api.routes.projects.core.get_repo",
                return_value=fake_repo,
            ),
            patch(
                "app.api.routes.projects.core.app.projects"
                ".get_ck_info_from_repo",
                return_value=ck_info,
            ),
            patch("app.api.routes.projects.core.push_and_expire"),
        ):
            r = client.delete(f"{base}/questions/{number}", headers=headers)
        with open(tmp_path / "calkit.yaml") as f:
            written = ryaml.load(f)
        return r, written

    questions = ["First?", {"question": "Second?", "answer": "Yes."}, "Third?"]
    r, written = delete(2, list(questions))
    assert r.status_code == 200, r.text
    assert written["questions"] == ["First?", "Third?"]
    # The index follows, so the numbers close up behind the deleted one
    db.refresh(project)
    assert sorted((q.number, q.question) for q in project.questions) == [
        (1, "First?"),
        (2, "Third?"),
    ]
    # Deleting the last one drops the key rather than leaving an empty list
    r, written = delete(1, ["Only?"])
    assert r.status_code == 200, r.text
    assert "questions" not in written
    # A number past the end is not found, and nothing is written
    (tmp_path / "calkit.yaml").unlink()
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_from_repo",
            return_value={"questions": ["One?"]},
        ),
    ):
        r = client.delete(f"{base}/questions/5", headers=headers)
    assert r.status_code == 404
    assert not (tmp_path / "calkit.yaml").exists()


def test_tables_listing_skips_evidence_at_another_ref() -> None:
    from app.api.routes.projects.core import _build_tables

    # A table cited only at another ref isn't a table of this one: the path
    # may not even exist here, so listing it gives the reader a dead link.
    ck_info = {
        "questions": [
            {
                "question": "q?",
                "evidence": [
                    {"kind": "table", "path": "tables/here.csv"},
                    {
                        "kind": "table",
                        "path": "tables/elsewhere.csv",
                        "git_ref": "v1.0",
                    },
                ],
            }
        ]
    }
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value=ck_info,
        ),
        patch(
            "app.api.routes.projects.core.get_repo_tree_for_ref",
            return_value=SimpleNamespace(is_file=lambda path: False),
        ),
        patch(
            "app.api.routes.projects.core.app.projects."
            "get_ck_info_and_dvc_outs_from_tree",
            return_value=({}, {}, {}, {}),
        ),
    ):
        tables = _build_tables(
            session=MagicMock(),
            project=SimpleNamespace(
                former_locations=[],
                path=None,
                owner_account_name="someone",
                address="proj",
                name="proj",
                file_locks=[],
            ),
            repo=SimpleNamespace(),
            ref=None,
            resolve_content=False,
            current_user=None,
        )
    paths = [t.path for t in tables]
    assert "tables/here.csv" in paths
    assert "tables/elsewhere.csv" not in paths


def test_get_featured_projects(client: TestClient, db: Session) -> None:
    """Curated order, public only, and unknown slugs skipped."""
    public_project, _ = _make_owner_with_project(db, client)
    public_project.is_public = True
    private_project, _ = _make_owner_with_project(db, client)
    private_project.is_public = False
    db.add(public_project)
    db.add(private_project)
    db.commit()
    db.refresh(public_project)
    db.refresh(private_project)
    public_slug = f"{public_project.owner_account.name}/{public_project.name}"
    private_slug = (
        f"{private_project.owner_account.name}/{private_project.name}"
    )
    # A slug for a project nobody can see, and one that doesn't exist at
    # all, both drop out rather than erroring or leaking their existence.
    with patch.object(
        settings,
        "FEATURED_PROJECTS",
        [private_slug, public_slug, "nobody/nothing"],
    ):
        response = client.get("/projects/featured")
    assert response.status_code == 200
    body = response.json()
    slugs = [f"{p['owner_account_name']}/{p['name']}" for p in body["data"]]
    assert slugs == [public_slug]
    assert body["count"] == 1
    # Configured order is the order returned, not creation order.
    second_public, _ = _make_owner_with_project(db, client)
    second_public.is_public = True
    db.add(second_public)
    db.commit()
    db.refresh(second_public)
    second_slug = f"{second_public.owner_account.name}/{second_public.name}"
    with patch.object(
        settings, "FEATURED_PROJECTS", [second_slug, public_slug]
    ):
        response = client.get("/projects/featured")
    assert [
        f"{p['owner_account_name']}/{p['name']}"
        for p in response.json()["data"]
    ] == [second_slug, public_slug]
    # An empty configuration is an empty section, not an error.
    with patch.object(settings, "FEATURED_PROJECTS", []):
        response = client.get("/projects/featured")
    assert response.status_code == 200
    assert response.json() == {"data": [], "count": 0}


# A pipeline that copies a figure and a table into the paper's folder, the
# way a map-paths stage stands in for a symlink
MAP_PATHS_CK_INFO = {
    "pipeline": {
        "stages": {
            "copy-to-paper": {
                "kind": "map-paths",
                "paths": [
                    {
                        "kind": "file-to-file",
                        "src": "figures/plot.png",
                        "dest": "paper/figures/plot.png",
                    },
                    {
                        "kind": "file-to-dir",
                        "src": "tables/t.csv",
                        "dest": "paper/tables",
                    },
                ],
            }
        }
    }
}


def _committed_repo(tmp_path, files: dict[str, str]):
    import git

    repo = git.Repo.init(tmp_path / "repo")
    for path, content in files.items():
        full = tmp_path / "repo" / path
        full.parent.mkdir(parents=True, exist_ok=True)
        full.write_text(content)
    repo.git.add(all=True)
    repo.git.commit("-m", "Initial")
    return repo


def test_figures_listing_skips_map_paths_copies(tmp_path) -> None:
    from app.api.routes.projects.core import _discover_figures

    repo = _committed_repo(
        tmp_path,
        {
            "calkit.yaml": "",
            "figures/plot.png": "png",
            "paper/figures/plot.png": "png",
            "paper/figures/hand-drawn.png": "png",
        },
    )
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={},
        ),
        patch(
            "app.api.routes.projects.core.app.projects."
            "get_ck_info_and_dvc_outs_from_tree",
            return_value=(MAP_PATHS_CK_INFO, {}, {}, {}),
        ),
    ):
        ctx = _discover_figures(
            project=SimpleNamespace(
                former_locations=[],
                path=None,
                owner_account_name="o",
                address="p",
                name="p",
                owner_github_name="o",
                git_repo_url="https://github.com/o/p",
            ),
            repo=repo,
            ref=None,
        )
    # The copy is the same figure; a file only in the paper's folder isn't
    assert sorted(f["path"] for f in ctx.figures) == [
        "figures/plot.png",
        "paper/figures/hand-drawn.png",
    ]


def test_figures_listing_includes_images_with_origins(tmp_path) -> None:
    from app.api.routes.projects.core import _discover_figures

    repo = _committed_repo(
        tmp_path,
        {
            "calkit.yaml": "",
            "plot.png": "png",
            "paper/drawn.png": "png",
            "paper/main.pdf": "pdf",
            "notes.png": "png",
        },
    )
    ck_info = {
        "pipeline": {
            "stages": {
                "plot": {
                    "kind": "python-script",
                    "outputs": [
                        "plot.png",
                        {"path": "results/r.json"},
                        "frames/frame-{n}.png",
                    ],
                },
                "export": {
                    "kind": "manual-step",
                    "outputs": [{"path": "paper/exported.png"}],
                },
                "paper": {"kind": "latex", "outputs": ["paper/main.pdf"]},
            }
        },
        "publications": [{"path": "paper/main.pdf"}],
        "misc": [
            {"path": "paper/drawn.png", "created_by": [{"name": "Pat"}]},
            {"path": "data/runs", "created_by": [{"name": "Pat"}]},
        ],
    }
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={},
        ),
        patch(
            "app.api.routes.projects.core.app.projects."
            "get_ck_info_and_dvc_outs_from_tree",
            return_value=(ck_info, {}, {}, {}),
        ),
    ):
        ctx = _discover_figures(
            project=SimpleNamespace(
                former_locations=[],
                path=None,
                owner_account_name="o",
                address="p",
                name="p",
                owner_github_name="o",
                git_repo_url="https://github.com/o/p",
            ),
            repo=repo,
            ref=None,
        )
    # Not the paper, an image nothing says anything about, or iterations
    assert sorted(f["path"] for f in ctx.figures) == [
        "paper/drawn.png",
        "paper/exported.png",
        "plot.png",
    ]


def test_tables_listing_skips_map_paths_copies(tmp_path) -> None:
    from app.api.routes.projects.core import _build_tables

    repo = _committed_repo(
        tmp_path,
        {
            "calkit.yaml": "",
            "tables/t.csv": "a,b\n1,2\n",
            "paper/tables/t.csv": "a,b\n1,2\n",
        },
    )
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value=MAP_PATHS_CK_INFO,
        ),
        patch(
            "app.api.routes.projects.core.app.projects."
            "get_ck_info_and_dvc_outs_from_tree",
            return_value=(MAP_PATHS_CK_INFO, {}, {}, {}),
        ),
    ):
        tables = _build_tables(
            session=MagicMock(),
            project=SimpleNamespace(
                former_locations=[],
                path=None,
                owner_account_name="o",
                address="p",
                name="p",
                file_locks=[],
            ),
            repo=repo,
            ref=None,
            resolve_content=False,
            current_user=None,
        )
    assert [t.path for t in tables] == ["tables/t.csv"]


def test_post_project_when_account_name_differs_from_github(
    client: TestClient, db: Session
) -> None:
    """A private project for yourself isn't mistaken for one for an org.

    Linking GitHub to an account created through Google or email leaves the
    Calkit account name alone, so the two names routinely differ. Deciding
    ownership from the account name sent those users down the org path,
    where creating a project for themselves failed on an org lookup.
    """
    suffix = uuid.uuid4().hex[:8]
    user = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"mismatch-{suffix}@example.com",
            password="testpassword123",
            # The two names deliberately differ, as they do after linking.
            account_name=f"account{suffix}",
            github_username=f"ghname{suffix}",
        ),
    )
    headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )
    repo = f"https://github.com/ghname{suffix}/proj-{suffix}"
    with (
        patch(
            "app.api.routes.projects.core.users.get_github_token",
            return_value="gh-token",
        ),
        patch(
            "app.api.routes.projects.core.orgs.get_org_by_github_name"
        ) as get_org,
        # A 404 from GitHub means "repo doesn't exist yet", and the create
        # that follows is where this test stops caring.
        patch(
            "app.api.routes.projects.core.requests.get",
            return_value=SimpleNamespace(
                status_code=404, json=lambda: {}, text=""
            ),
        ),
        patch(
            "app.api.routes.projects.core.requests.post",
            return_value=SimpleNamespace(
                status_code=500, json=lambda: {}, text="stop here"
            ),
        ),
    ):
        resp = client.post(
            "/projects",
            headers=headers,
            json={
                "name": f"proj-{suffix}",
                "title": "A private project for myself",
                "is_public": False,
                "git_repo_url": repo,
            },
        )
    # The org path is never taken, so no org lookup and no "Could not fetch
    # org from GitHub". What it fails on instead is the stubbed repo create.
    get_org.assert_not_called()
    assert "org" not in resp.text.lower()


def test_post_project_empty_repo(client: TestClient, db: Session) -> None:
    suffix = uuid.uuid4().hex[:8]
    user = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"empty-{suffix}@example.com",
            password="testpassword123",
            account_name=f"empty{suffix}",
            github_username=f"empty{suffix}",
        ),
    )
    headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )
    created: list[dict] = []

    def create_repo(url: str, json: dict, headers: dict):
        created.append(json)
        return SimpleNamespace(
            status_code=201,
            json=lambda: {
                "html_url": f"https://github.com/empty{suffix}/{json['name']}"
            },
        )

    def post(body: dict):
        with (
            patch(
                "app.api.routes.projects.core.users.get_github_token",
                return_value="gh-token",
            ),
            patch(
                "app.api.routes.projects.core.requests.get",
                return_value=SimpleNamespace(
                    status_code=404, json=lambda: {}, text=""
                ),
            ),
            patch(
                "app.api.routes.projects.core.requests.post",
                side_effect=create_repo,
            ),
            patch("app.api.routes.projects.core.get_repo") as get_repo,
        ):
            resp = client.post("/projects", headers=headers, json=body)
        return resp, get_repo

    # An existing project pushes its own history, so the repo is left with
    # no commits for it to be rejected by, and the hub writes nothing to it
    name = f"proj-{suffix}"
    resp, get_repo = post(
        {
            "name": name,
            "title": "Connected from the CLI",
            "is_public": False,
            "git_repo_url": f"https://github.com/empty{suffix}/{name}",
            "git_repo_exists": False,
            "empty_repo": True,
        }
    )
    assert resp.status_code == 200, resp.text
    assert "gitignore_template" not in created[-1]
    get_repo.assert_not_called()
    assert resp.json()["name"] == name
    # A new project from the web still gets the scaffold
    name = f"web-{suffix}"
    post(
        {
            "name": name,
            "title": "Created on the web",
            "is_public": False,
            "git_repo_url": f"https://github.com/empty{suffix}/{name}",
            "git_repo_exists": False,
        }
    )
    assert created[-1]["gitignore_template"] == "Python"
    # A template's content has to go somewhere
    name = f"tmpl-{suffix}"
    resp, _ = post(
        {
            "name": name,
            "title": "From a template",
            "is_public": False,
            "git_repo_url": f"https://github.com/empty{suffix}/{name}",
            "git_repo_exists": False,
            "empty_repo": True,
            "template": "calkit/example-basic",
        }
    )
    assert resp.status_code == 400


def test_post_project_git_repo_url_validation(
    client: TestClient, db: Session
) -> None:
    suffix = uuid.uuid4().hex[:8]
    user = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"repourl-{suffix}@example.com",
            password="testpassword123",
            account_name=f"repourl{suffix}",
            github_username=f"repourl{suffix}",
        ),
    )
    headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )
    # Stop at the repo create that follows validation
    gh_get = SimpleNamespace(status_code=404, json=lambda: {}, text="")

    def post(git_repo_url: str):
        with (
            patch(
                "app.api.routes.projects.core.users.get_github_token",
                return_value="gh-token",
            ),
            patch(
                "app.api.routes.projects.core.requests.get",
                return_value=gh_get,
            ) as get,
            patch(
                "app.api.routes.projects.core.requests.post",
                return_value=SimpleNamespace(
                    status_code=500, json=lambda: {}, text="stop here"
                ),
            ),
        ):
            resp = client.post(
                "/projects",
                headers=headers,
                json={
                    "name": f"proj-{suffix}",
                    "title": "Repo URL validation",
                    "is_public": True,
                    "git_repo_url": git_repo_url,
                },
            )
        return resp, get

    # Anything but an https github.com repo URL is rejected up front
    for bad in [
        f"javascript://github.com/%0Aalert(1)//repourl{suffix}/proj",
        f"http://github.com/repourl{suffix}/proj",
        f"https://github.com.evil.com/repourl{suffix}/proj",
        f"https://user@github.com/repourl{suffix}/proj",
        f"https://github.com/repourl{suffix}/proj/extra",
        f"https://github.com/repourl{suffix}/proj?x=1",
        "https://github.com/",
    ]:
        resp, get = post(bad)
        assert resp.status_code == 400, bad
        get.assert_not_called()
    # A valid one is normalized before GitHub is asked about it
    for good in [
        f"https://www.github.com/repourl{suffix}/proj",
        f"https://GitHub.com/repourl{suffix}/proj/",
        f"https://github.com/repourl{suffix}/proj.git",
        f"https://github.com/repourl{suffix}/proj.git/",
    ]:
        resp, get = post(good)
        assert resp.status_code != 400, resp.text
        get.assert_called_once()
        assert get.call_args.args[0] == (
            f"https://api.github.com/repos/repourl{suffix}/proj"
        )


def test_project_collaborator_access(client: TestClient, db: Session) -> None:
    from app.models import Org, UserOrgMembership

    suffix = uuid.uuid4().hex[:8]
    org = Org(
        account=Account(
            name=f"org{suffix}",
            display_name="Org",
            github_name=f"org{suffix}",
        )
    )
    db.add(org)
    db.commit()
    db.refresh(org)
    project = Project(
        name=f"proj-{suffix}",
        title="Project",
        git_repo_url=f"https://github.com/org{suffix}/proj-{suffix}",
        owner_account_id=org.account.id,
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    assert project.name is not None
    # Each user's access on GitHub, their role in the org, their role on the
    # project, and whether GitHub was asked about them before
    cases: dict[str, tuple[str | None, str | None, str | None, bool]] = {
        "admin": ("admin", "admin", None, False),
        "member": ("write", "write", None, True),
        "newmember": ("write", "read", None, False),
        "outsider": ("read", None, None, True),
        "granted": ("read", None, "write", True),
        "native": (None, None, "read", True),
        "orgonly": (None, "read", None, False),
    }
    made = {}
    # More than fit on one page of GitHub's list
    on_github: dict[str, str] = {f"filler{i}": "read" for i in range(100)}
    on_github[f"nohub{suffix}"] = "maintain"
    for name, (github, org_role, role, looked_up) in cases.items():
        login = f"{name}{suffix}"
        user = users.create_user(
            session=db,
            user_create=UserCreate(
                email=f"{login}@example.com",
                password="testpassword123",
                account_name=login,
                github_username=login,
            ),
        )
        made[name] = user
        if github is not None:
            on_github[login] = github
        if org_role is not None:
            db.add(
                UserOrgMembership(
                    user=user, org=org, role_id=ROLE_IDS[org_role]
                )
            )
        if looked_up:
            db.add(
                UserProjectAccess(
                    user_id=user.id,
                    project_id=project.id,
                    github_access=github,
                    role_id=None if role is None else ROLE_IDS[role],
                )
            )
    db.commit()
    headers = {
        name: authentication_token_from_email(
            client=client, email=user.email, db=db
        )
        for name, user in made.items()
    }
    ignores_changes = False
    list_status = 200
    permission_status = 200
    puts = []

    def get_permissions(role: str) -> dict[str, bool]:
        rank = ["read", "write", "maintain", "admin"].index(role)
        return {"pull": True, "push": rank >= 1, "admin": rank == 3}

    def fake_get(url: str, **kwargs: Any) -> SimpleNamespace:
        # The repo, with what whoever asks can do, who's only the admin here
        if "/collaborators" not in url:
            return SimpleNamespace(
                status_code=200,
                json=lambda: {
                    "permissions": get_permissions("admin"),
                    "id": 1,
                    "owner": {"id": 2},
                    "created_at": "2020-01-01T00:00:00Z",
                },
            )
        rest = url.split("/collaborators", 1)[1].strip("/")
        if not rest:
            size = kwargs["params"]["per_page"]
            start = (kwargs["params"]["page"] - 1) * size
            return SimpleNamespace(
                status_code=list_status,
                json=lambda: [
                    {
                        "login": login,
                        "type": "User",
                        "role_name": role,
                        "permissions": get_permissions(role),
                    }
                    for login, role in list(on_github.items())[
                        start : start + size
                    ]
                ],
                text="",
            )
        login = rest.removesuffix("/permission")
        if rest.endswith("/permission"):
            return SimpleNamespace(
                status_code=permission_status,
                # Which doesn't tell a maintainer from a writer
                json=lambda: {
                    "permission": on_github.get(login, "none").replace(
                        "maintain", "write"
                    )
                },
                headers={},
            )
        return SimpleNamespace(
            status_code=204 if login in on_github else 404, text=""
        )

    def fake_delete(url: str, **kwargs: Any) -> SimpleNamespace:
        on_github.pop(url.rsplit("/", 1)[1], None)
        return SimpleNamespace(status_code=204, text="")

    def fake_put(
        url: str, json: dict[str, str], **kwargs: Any
    ) -> SimpleNamespace:
        login = url.rsplit("/", 1)[1]
        puts.append((login, json["permission"]))
        if not ignores_changes:
            on_github[login] = {"pull": "read", "push": "write"}.get(
                json["permission"], "admin"
            )
        return SimpleNamespace(status_code=204, text="")

    base = f"/projects/org{suffix}/{project.name}"

    def get_listed(by: str = "admin") -> dict[str, dict[str, Any]]:
        resp = client.get(f"{base}/collaborators", headers=headers[by])
        assert resp.status_code == 200, resp.text
        return {
            c["github_username"].removesuffix(suffix): c
            for c in resp.json()
            if not c["github_username"].startswith("filler")
        }

    def get_access(name: str) -> tuple[str | None, str | None]:
        found = get_listed()[name]
        return found["calkit_access"], found["github_access"]

    def get_path(name: str) -> str:
        by_id = name in ("native", "orgonly")
        return f"by-user/{made[name].id}" if by_id else name + suffix

    def patch_access(name: str, access: str, by: str = "admin") -> Any:
        path = get_path(name)
        return client.patch(
            f"{base}/collaborators/{path}",
            headers=headers[by],
            json={"access": access},
        )

    with (
        patch("app.users.get_github_token", return_value="token"),
        patch("app.projects.requests.get", side_effect=fake_get),
        patch("app.projects.requests.put", side_effect=fake_put),
        patch("app.projects.requests.delete", side_effect=fake_delete),
    ):
        listed = get_listed()
        assert {
            name: (c["calkit_access"], c["github_access"])
            for name, c in listed.items()
        } == {
            "admin": ("owner", "admin"),
            "member": ("write", "write"),
            "newmember": ("write", "write"),
            "outsider": ("read", "read"),
            "granted": ("write", "read"),
            "native": ("read", "none"),
            "orgonly": ("read", "none"),
            "nohub": (None, "maintain"),
        }
        assert listed["member"]["user_id"] == str(made["member"].id)
        assert listed["member"]["email"] == made["member"].email
        # Those who can't write aren't told anyone's email
        assert all(
            c["email"] is None for c in get_listed(by="outsider").values()
        )
        # Nor are those outside the org told who else is in it
        assert "orgonly" not in get_listed(by="outsider")
        assert "orgonly" in get_listed(by="newmember")
        # What's listed is what the hub enforces
        for name, user in made.items():
            db.expire_all()
            enforced = projects_module.get_project(
                session=db,
                owner_name=f"org{suffix}",
                project_name=project.name,
                current_user=user,
            ).current_user_access
            assert enforced == listed[name]["calkit_access"], name
        # Changing a GitHub collaborator's access changes both, including a
        # role on the hub, which would otherwise outrank it
        for name, access in [
            ("member", "read"),
            ("member", "admin"),
            ("outsider", "write"),
            ("granted", "read"),
        ]:
            resp = patch_access(name, access)
            assert resp.status_code == 200, resp.text
            assert get_access(name) == (access, access)
        # Though not if it's the same there already, e.g., for a maintainer
        n_puts = len(puts)
        resp = client.patch(
            f"{base}/collaborators/nohub{suffix}",
            headers=headers["admin"],
            json={"access": "write"},
        )
        assert resp.status_code == 200, resp.text
        assert len(puts) == n_puts
        assert get_access("nohub") == (None, "maintain")
        # One who has no account only has it changed on GitHub
        resp = client.patch(
            f"{base}/collaborators/nohub{suffix}",
            headers=headers["admin"],
            json={"access": "read"},
        )
        assert resp.status_code == 200, resp.text
        assert get_access("nohub") == (None, "read")
        # One who isn't on GitHub only has it changed on the hub
        n_puts = len(puts)
        for name in ["native", "orgonly"]:
            assert patch_access(name, "write").status_code == 200
            assert get_access(name) == ("write", "none")
        # Someone with no access to it has to be added first
        stranger = create_random_user(db)
        resp = client.patch(
            f"{base}/collaborators/by-user/{stranger.id}",
            headers=headers["admin"],
            json={"access": "read"},
        )
        assert resp.status_code == 404
        # And isn't invited there
        resp = client.patch(
            f"{base}/collaborators/native{suffix}",
            headers=headers["admin"],
            json={"access": "read"},
        )
        assert resp.status_code == 404
        # Only admins can change it, and not their own or an org admin's
        assert patch_access("member", "read", by="outsider").status_code == 403
        assert patch_access("native", "admin", by="native").status_code == 403
        assert patch_access("admin", "read").status_code == 400
        assert patch_access("admin", "read", by="member").status_code == 400
        assert patch_access("outsider", "owner").status_code == 422
        assert len(puts) == n_puts
        # If GitHub keeps what they had, e.g., from a team, so does the hub
        ignores_changes = True
        resp = patch_access("outsider", "read")
        assert resp.status_code == 400
        assert "GitHub still gives write" in resp.json()["detail"]
        # Though the hub keeps to what was asked for, even for someone it
        # already gave less than GitHub, and agrees when listing projects
        assert get_access("outsider") == ("read", "write")
        assert patch_access("outsider", "read").status_code == 400
        assert get_access("outsider") == ("read", "write")
        for name, writable in [("outsider", False), ("newmember", True)]:
            resp = client.get(
                "/projects",
                params={
                    "owner_name": f"org{suffix}",
                    "min_access_level": "write",
                },
                headers=headers[name],
            )
            assert resp.status_code == 200, resp.text
            assert bool(resp.json()["data"]) == writable, name
        # And isn't lowered from a role by a change that failed
        db.expire_all()
        row = db.get(UserProjectAccess, (made["outsider"].id, project.id))
        assert row is not None
        row.role_id = ROLE_IDS["admin"]
        db.add(row)
        db.commit()
        resp = patch_access("outsider", "admin")
        assert resp.status_code == 400
        assert not resp.json()["detail"].startswith("Only changed")
        assert get_access("outsider") == ("admin", "write")
        ignores_changes = False
        # If it won't say what they ended up with, it's what was asked for
        permission_status = 502
        assert patch_access("outsider", "read").status_code == 200
        assert get_access("outsider") == ("read", "read")
        permission_status = 200
        # Someone's found whatever the case of their username, which goes in
        # URLs, so can only be one
        resp = client.patch(
            f"{base}/collaborators/ADMIN{suffix}",
            headers=headers["member"],
            json={"access": "read"},
        )
        assert resp.status_code == 400
        resp = client.patch(
            f"{base}/collaborators/admin{suffix}%3F",
            headers=headers["member"],
            json={"access": "read"},
        )
        assert resp.status_code == 422
        # Those the hub knows have access are still listed if GitHub can't be
        # asked, e.g., since the app isn't installed on the repo, though it
        # says what access whoever is asking has
        assert all(c["github_listed"] for c in get_listed().values())
        list_status = 403
        assert not any(c["github_listed"] for c in get_listed().values())
        assert {
            name: (c["calkit_access"], c["github_access"])
            for name, c in get_listed().items()
        } == {
            "admin": ("owner", "admin"),
            "member": ("admin", None),
            "newmember": ("write", None),
            "outsider": ("read", None),
            "granted": ("read", None),
            "native": ("write", None),
            "orgonly": ("write", None),
        }
        # Only members can see them, including those who can just read, and
        # not everyone who can read a public project
        project.is_public = True
        db.add(project)
        db.commit()
        headers["stranger"] = authentication_token_from_email(
            client=client, email=stranger.email, db=db
        )
        for name, is_member in [
            ("admin", True),
            ("granted", True),
            ("orgonly", True),
            ("stranger", False),
        ]:
            resp = client.get(base, headers=headers[name])
            assert resp.status_code == 200, resp.text
            assert resp.json()["current_user_is_member"] == is_member, name
            resp = client.get(f"{base}/collaborators", headers=headers[name])
            assert resp.status_code == (200 if is_member else 403), name
        resp = client.get(base)
        assert resp.status_code == 200, resp.text
        assert not resp.json()["current_user_is_member"]
        # Removing someone leaves them nothing on the hub, whether from a role
        # there or what GitHub said before, even if their role was lowered
        db.refresh(project)
        project.is_public = False
        db.add(project)
        list_status = 200
        for name in ["native", "granted"]:
            row = db.get(UserProjectAccess, (made[name].id, project.id))
            assert row is not None
            row.github_access = "write"
            row.role_id = ROLE_IDS["read"]
            db.add(row)
        db.commit()
        for name in ["native", "granted"]:
            url = f"{base}/collaborators/{get_path(name)}"
            resp = client.delete(url, headers=headers["admin"])
            assert resp.status_code == 200, resp.text
            assert name not in get_listed()
            resp = client.get(base, headers=headers[name])
            assert resp.status_code == 403, name
        # Being in the org isn't the project's to take away
        row = db.get(UserProjectAccess, (made["orgonly"].id, project.id))
        assert row is not None
        db.refresh(row)
        row.role_id = None
        db.add(row)
        db.commit()
        resp = client.delete(
            f"{base}/collaborators/{get_path('orgonly')}",
            headers=headers["admin"],
        )
        assert resp.status_code == 400
        assert "org membership" in resp.json()["detail"]
        url = f"{base}/collaborators/{get_path('native')}"
        assert client.delete(url, headers=headers["admin"]).status_code == 404
        # Including someone the hub only knows about from GitHub
        row = db.get(UserProjectAccess, (made["native"].id, project.id))
        assert row is not None
        db.refresh(row)
        row.github_access = "write"
        db.add(row)
        db.commit()
        assert client.delete(url, headers=headers["admin"]).status_code == 200
        assert "native" not in get_listed()


def test_post_project_org_repo_collaborator(
    client: TestClient, db: Session
) -> None:
    from app.orgs import get_org_by_github_name

    suffix = uuid.uuid4().hex[:8]
    user = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"collab-{suffix}@example.com",
            password="testpassword123",
            account_name=f"collab{suffix}",
            github_username=f"collab{suffix}",
        ),
    )
    headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )
    org_github_name = f"Org-{suffix}"
    permissions = {"admin": False, "maintain": False, "push": False}
    install_status = 404

    def fake_get(url: str, headers: dict, timeout: int | None = None):
        if url.endswith("/installation"):
            return SimpleNamespace(
                status_code=install_status, json=lambda: {}, text=""
            )
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "owner": {"login": org_github_name, "type": "Organization"},
                "private": True,
                "description": "An org's repo",
                "permissions": permissions,
            },
        )

    def post(name: str, git_repo_exists: bool = True):
        with (
            patch(
                "app.api.routes.projects.core.users.get_github_token",
                return_value="gh-token",
            ),
            patch(
                "app.api.routes.projects.core.github.create_app_token",
                return_value="jwt",
            ),
            patch(
                "app.api.routes.projects.core.requests.get",
                side_effect=fake_get,
            ),
        ):
            return client.post(
                "/projects",
                headers=headers,
                json={
                    "name": name,
                    "title": "An org's project",
                    "git_repo_url": (
                        f"https://github.com/{org_github_name}/{name}"
                    ),
                    "git_repo_exists": git_repo_exists,
                },
            )

    # Without belonging to the org, a new repo can't be made in it
    resp = post(f"new-{suffix}", git_repo_exists=False)
    assert resp.status_code == 403
    assert "Can only create" in resp.json()["detail"]
    # Nor can an existing one be added with only read access
    resp = post(f"push-{suffix}")
    assert resp.status_code == 403
    assert "write access" in resp.json()["detail"]
    # Someone with write access can, once the app is installed on the repo
    permissions = {"admin": False, "maintain": False, "push": True}
    resp = post(f"noapp-{suffix}")
    assert resp.status_code == 400
    assert "not installed" in resp.json()["detail"]
    assert get_org_by_github_name(db, org_github_name) is None
    install_status = 200
    # An org named for one of the hub's pages can't be added
    real_org_github_name = org_github_name
    org_github_name = "Privacy"
    resp = post(f"reserved-{suffix}")
    assert resp.status_code == 422
    assert get_org_by_github_name(db, org_github_name) is None
    org_github_name = real_org_github_name
    name = f"widget-{suffix}"
    resp = post(name)
    assert resp.status_code == 200, resp.text
    assert resp.json()["is_public"] is False
    # The org is added with nobody in it, and owns the project
    db.expire_all()
    org = get_org_by_github_name(db, org_github_name)
    assert org is not None
    assert org.github_name == org_github_name
    assert org.user_memberships == []
    project = db.exec(select(Project).where(Project.name == name)).one()
    assert project.owner_account_id == org.account.id
    # Its creator can open it and sees it listed without asking GitHub again
    resp = client.get(
        f"/projects/{org_github_name.lower()}/{name}", headers=headers
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["current_user_access"] == "write"
    resp = client.get("/projects", headers=headers)
    assert name in [p["name"] for p in resp.json()["data"]]
    # A second repo of the org goes to the same org
    resp = post(f"second-{suffix}")
    assert resp.status_code == 200, resp.text
    assert resp.json()["owner_account_id"] == str(org.account.id)
    # Another collaborator finds it by its repo before ever opening it,
    # which is how 'calkit update remote' looks for it, while someone the
    # repo isn't shared with still doesn't
    other = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"other-{suffix}@example.com",
            password="testpassword123",
            account_name=f"other{suffix}",
            github_username=f"other{suffix}",
        ),
    )
    other_headers = authentication_token_from_email(
        client=client, email=other.email, db=db
    )
    for permission, expected in [("none", []), ("write", [name])]:
        db.exec(
            delete(UserProjectAccess).where(
                UserProjectAccess.user_id == other.id
            )
        )
        db.commit()
        with (
            patch("app.users.get_github_token", return_value="gh-token"),
            patch(
                "app.projects.requests.get",
                return_value=SimpleNamespace(
                    status_code=200,
                    json=lambda: {
                        "permission": permission,
                        "id": 1,
                        "owner": {"id": 2},
                        "created_at": "2020-01-01T00:00:00Z",
                    },
                ),
            ),
        ):
            resp = client.get(
                "/projects",
                headers=other_headers,
                params={"github_repo": f"{org_github_name}/{name}"},
            )
        assert resp.status_code == 200, resp.text
        assert [p["name"] for p in resp.json()["data"]] == expected


def test_post_project_in_repo_subfolder(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    suffix = uuid.uuid4().hex[:8]
    gh_name = f"mono{suffix}"
    user = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"mono-{suffix}@example.com",
            password="testpassword123",
            account_name=gh_name,
            github_username=gh_name,
        ),
    )
    headers = authentication_token_from_email(
        client=client, email=user.email, db=db
    )
    # The repo's calkit.yaml files, by folder; the root lists one subproject
    ck_files = {
        "": "name: root\nsubprojects:\n  - path: paper\n",
        "paper/": "name: paper\ntitle: The paper\ndescription: What we found\n",
        "examples/demo/": "name: demo\n",
    }

    def fake_get(url: str, headers: dict, timeout: int | None = None):
        # A symlink, or a file, which GitHub describes on its own rather than
        # listing what's in it
        if url.endswith("/contents/a-link"):
            return SimpleNamespace(
                status_code=200, text="", json=lambda: {"type": "symlink"}
            )
        if "/contents/" in url:
            folder = url.split("/contents/", 1)[1].removesuffix("calkit.yaml")
            if folder in ck_files:
                return SimpleNamespace(
                    status_code=200,
                    text=ck_files[folder],
                    json=lambda: {},
                )
            return SimpleNamespace(status_code=404, text="", json=lambda: {})
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "owner": {"login": gh_name, "type": "User"},
                "private": False,
                "description": "A repo of projects",
            },
        )

    def post(
        name: str,
        path: str | None,
        git_repo_exists: bool = True,
        repo_name: str = "repo",
    ):
        with (
            patch(
                "app.api.routes.projects.core.users.get_github_token",
                return_value="gh-token",
            ),
            patch(
                "app.api.routes.projects.core.requests.get",
                side_effect=fake_get,
            ),
            patch("app.projects.requests.get", side_effect=fake_get),
        ):
            return client.post(
                "/projects",
                headers=headers,
                json={
                    "name": name,
                    "title": f"Project {name}",
                    "git_repo_url": f"https://github.com/{gh_name}/{repo_name}",
                    "git_repo_exists": git_repo_exists,
                    "path": path,
                },
            )

    # The root and two subfolders can each hold a project
    resp = post("paper", "paper/")
    assert resp.status_code == 200, resp.text
    assert resp.json()["path"] == "paper"
    # Called what its calkit.yaml says, over the form's guess, and without a
    # description of its own, the repo's
    assert resp.json()["title"] == "The paper"
    assert resp.json()["description"] == "What we found"
    resp = post("root", None)
    assert resp.status_code == 200, resp.text
    assert resp.json()["path"] is None
    # Named by its calkit.yaml, which the CLI addresses it by, over the
    # form's guess from the repo
    resp = post("repo", "./examples/demo")
    assert resp.status_code == 200, resp.text
    assert resp.json()["path"] == "examples/demo"
    assert resp.json()["name"] == "demo"
    # Keeping the form's title, since its calkit.yaml has none
    assert resp.json()["title"] == "Project repo"
    assert resp.json()["description"] == "A repo of projects"
    # But only one per folder
    for name, path in [("root-again", "."), ("demo-again", "examples/demo")]:
        resp = post(name, path)
        assert resp.status_code == 409, resp.text
    # And a name is in a project's URL, so its owner can use it only once
    resp = post("demo", "elsewhere")
    assert resp.status_code == 409, resp.text
    assert "already used" in resp.json()["detail"]
    # A folder has to be in the repo, and a project in a subfolder can't be
    # scaffolded into a new repo
    for name, path, exists, detail in [
        ("upward", "../elsewhere", True, "isn't a folder"),
        ("linked", "a-link", True, "isn't a folder"),
        ("abs", "/paper", True, "relative"),
        ("new", "fresh", False, "existing repo"),
    ]:
        resp = post(name, path, git_repo_exists=exists)
        assert resp.status_code == 400, resp.text
        assert detail in resp.json()["detail"]
    # A name sent rather than guessed is kept over its calkit.yaml's, and one
    # from its calkit.yaml is checked like one sent
    ck_files["typed/"] = "name: from-yaml\n"
    ck_files["tilde/"] = "name: a~b\n"
    ck_files["taken/"] = "name: demo\n"
    resp = post("chosen", "typed", repo_name="other")
    assert resp.status_code == 200, resp.text
    assert resp.json()["name"] == "chosen"
    resp = post("tilde", "tilde", repo_name="other")
    assert resp.status_code == 400, resp.text
    assert "tilde/calkit.yaml can't contain '~'" in resp.json()["detail"]
    resp = post("other", "taken", repo_name="other")
    assert resp.status_code == 409, resp.text
    assert "rename it in taken/calkit.yaml" in resp.json()["detail"]
    # The paper was added before the root that lists it, and is nested once
    # another folder's project reads the root's calkit.yaml, which frees its
    # name; the example is a neighbor in the same repo, not a part
    db.expire_all()
    projects = {
        p.address: p
        for p in db.exec(
            select(Project).where(
                Project.git_repo_url == f"https://github.com/{gh_name}/repo"
            )
        ).all()
    }
    assert set(projects) == {"root", "root~paper", "demo"}
    assert projects["root~paper"].superproject_id == projects["root"].id
    assert projects["demo"].superproject_id is None
    # Added after its superproject, a subproject is linked right away
    ck_files["paper/figs/"] = "name: figs\n"
    ck_files["paper/"] = "name: paper\nsubprojects:\n  - path: figs\n"
    resp = post("figs", "paper/figs")
    assert resp.status_code == 200, resp.text
    assert resp.json()["superproject_id"] == str(projects["root~paper"].id)
    assert resp.json()["name"] == "root~paper~figs"
    # A subproject nested in the root is named after it, which the routes
    # address it by, and is listed on the root's page with the root's own
    # subprojects of their own, but not among the owner's projects
    nested = Project(
        subproject_name="notes",
        title="Notes",
        description="Lab notes",
        git_repo_url=f"https://github.com/{gh_name}/repo",
        path="notes",
        owner_account_id=projects["root"].owner_account_id,
        superproject_id=projects["root"].id,
        is_public=projects["root"].is_public,
    )
    # So is a submodule whose repo isn't a project of its own, at its folder
    solver = Project(
        subproject_name="solver",
        title="Solver",
        git_repo_url=f"https://github.com/{gh_name}/solver",
        owner_account_id=projects["root"].owner_account_id,
        superproject_id=projects["root"].id,
        is_public=projects["root"].is_public,
    )
    db.add_all([nested, solver])
    db.commit()
    repo = git.Repo.init(tmp_path / "checkout")
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    (tmp_path / "checkout" / "calkit.yaml").write_text(
        "name: root\nsubprojects:\n  - path: vendor/solver\n"
    )
    (tmp_path / "checkout" / ".gitmodules").write_text(
        '[submodule "solver"]\n\tpath = vendor/solver\n'
        f"\turl = git@github.com:{gh_name}/solver.git\n"
    )
    repo.git.add(["calkit.yaml", ".gitmodules"])
    repo.git.commit(["-m", "Start"])

    def get_extended(name: str) -> dict:
        with (
            patch("app.api.routes.projects.core.get_repo", return_value=repo),
            patch("app.github.repo_is_public", return_value=True),
        ):
            resp = client.get(
                f"/projects/{gh_name}/{name}",
                headers=headers,
                params={"get_extended_info": True},
            )
        assert resp.status_code == 200, resp.text
        return resp.json()

    root = get_extended("root")
    assert root["repo_project"] is None
    assert [
        (s["name"], s["title"], s["project"], s["nested"], s["path"])
        for s in root["subprojects"]
    ] == [
        ("notes", "Notes", f"{gh_name}/root~notes", True, "notes"),
        ("paper", "The paper", f"{gh_name}/root~paper", True, "paper"),
        ("solver", "Solver", f"{gh_name}/root~solver", True, "vendor/solver"),
    ]
    notes = get_extended("root~notes")
    assert (notes["superproject"], notes["repo_project"]) == (
        f"{gh_name}/root",
        f"{gh_name}/root",
    )
    # A project in a folder names the repo's root project, and a subproject
    # its superproject too; a neighbor names only the root
    paper = get_extended("root~paper")
    assert (paper["superproject"], paper["repo_project"]) == (
        f"{gh_name}/root",
        f"{gh_name}/root",
    )
    demo = get_extended("demo")
    assert (demo["superproject"], demo["repo_project"]) == (
        None,
        f"{gh_name}/root",
    )
    listed = {
        p["name"]
        for p in client.get("/user/projects", headers=headers).json()["data"]
    }
    assert "root~notes" not in listed and "root" in listed
    found = client.get(
        "/projects",
        headers=headers,
        params={"github_repo": f"{gh_name}/repo"},
    ).json()["data"]
    assert "root~notes" in {p["name"] for p in found}
    # Its collaborators are its top-level project's
    for route, body in [
        ("collaborators/by-email", {"email": user.email}),
    ]:
        resp = client.post(
            f"/projects/{gh_name}/root~notes/{route}",
            headers=headers,
            json=body,
        )
        assert resp.status_code == 400, resp.text
        assert "which subprojects share" in resp.json()["detail"]
    # Its top-level project's owner can delete a submodule nested in it,
    # though GitHub may not let them write to its repo, which only removes
    # the hub's view of it
    vendored = Project(
        subproject_name="vendored",
        title="Vendored",
        git_repo_url=f"https://github.com/other{suffix}/vendored",
        owner_account_id=projects["root"].owner_account_id,
        superproject_id=projects["root"].id,
    )
    db.add(vendored)
    db.commit()
    vendored_id = vendored.id
    resp = client.delete(f"/projects/{gh_name}/root~vendored", headers=headers)
    assert resp.status_code == 200, resp.text
    db.expire_all()
    assert db.get(Project, vendored_id) is None
    # Its repo added as a project, the submodule's row becomes it, keeping
    # its data, and its superproject finds it when shown
    resp = post("solver", None, repo_name="solver")
    assert resp.status_code == 200, resp.text
    assert (resp.json()["id"], resp.json()["name"]) == (
        str(solver.id),
        "solver",
    )
    assert resp.json()["superproject_id"] is None
    assert [
        (s["name"], s["project"], s["nested"], s["path"])
        for s in get_extended("root")["subprojects"]
    ][-1] == ("solver", f"{gh_name}/solver", False, "vendor/solver")
    # And nobody can name a project like one
    resp = post("odd~name", "odd")
    assert resp.status_code == 400, resp.text


def test_post_project_dataset_provenance(
    client: TestClient, db: Session
) -> None:
    """Each way a dataset joins a project writes the right calkit.yaml."""
    project, headers = _make_owner_with_project(db, client)
    url = f"/projects/{project.owner_account.name}/{project.name}/datasets"
    written: list[dict] = []

    class FakeRepo:
        working_dir = "/tmp/does-not-matter"
        git = SimpleNamespace(
            add=lambda *a, **k: None,
            commit=lambda *a, **k: None,
            push=lambda *a, **k: None,
        )
        active_branch = SimpleNamespace(name="main")
        head = SimpleNamespace(commit=SimpleNamespace(hexsha="0" * 40))

    def post(body: dict, existing_path: bool = False):
        ck_info: dict = {"datasets": list(written)}
        with (
            patch(
                "app.api.routes.projects.core.get_repo",
                return_value=FakeRepo(),
            ),
            patch(
                "app.api.routes.projects.core.app.projects."
                "get_ck_info_from_repo",
                return_value=ck_info,
            ),
            # This test is about what gets written to calkit.yaml; the
            # fetching of imports has its own test with a real repo
            patch(
                "app.api.routes.projects.core.app.imports.fetch_files",
                side_effect=lambda files, wdir, path: (path, [path]),
            ),
            patch(
                "app.api.routes.projects.core.app.imports.fetch_git_path",
                return_value="c0ffee0123456789c0ffee0123456789c0ffee01",
            ),
            patch(
                "app.api.routes.projects.core.app.imports.resolve_doi_files",
                return_value={"x.csv": "https://example.org/x.csv"},
            ),
            patch(
                "app.api.routes.projects.core.calkit.get_size",
                return_value=0,
            ),
            patch(
                "app.api.routes.projects.core.get_zip_path_map_from_repo",
                return_value={},
            ),
            patch(
                "app.api.routes.projects.core.app.projects."
                "get_repo_tree_for_ref",
                return_value=None,
            ),
            patch(
                "app.api.routes.projects.core.app.projects."
                "dvc_outputs_from_tree",
                return_value={},
            ),
            patch(
                "app.api.routes.projects.core.os.path.isfile",
                return_value=existing_path,
            ),
            patch("builtins.open", new_callable=lambda: _fake_open),
            # calkit.yaml is dumped to a path with this
            patch("calkit.core.write_text"),
            patch("app.api.routes.projects.core.mixpanel.track"),
        ):
            resp = client.post(url, headers=headers, json=body)
        if resp.status_code == 200:
            written[:] = ck_info["datasets"]
        return resp

    import contextlib
    import io

    @contextlib.contextmanager
    def _fake_open(*args, **kwargs):
        yield io.StringIO()

    # A DOI, the most durable provenance there is.
    resp = post(
        {
            "path": "data/doi.csv",
            "imported_from": {
                "doi": "10.5281/zenodo.1",
                "date": "2026-01-02",
            },
        }
    )
    assert resp.status_code == 200, resp.text
    assert written[-1]["imported_from"] == {
        "doi": "10.5281/zenodo.1",
        "date": "2026-01-02",
    }
    # The DB shape holds this as a string, so the response carries it as
    # JSON a client can parse rather than a Python repr.
    import json

    assert (
        json.loads(resp.json()["imported_from"])
        == written[-1]["imported_from"]
    )
    # A Git repo pinned to a revision.
    resp = post(
        {
            "path": "data/repo.csv",
            "imported_from": {
                "git_repo_url": "https://github.com/a/b",
                "git_ref": "deadbeef",
                "path": "out.csv",
            },
        }
    )
    assert resp.status_code == 200, resp.text
    # What was actually fetched is what's written, whatever was asked for
    assert (
        written[-1]["imported_from"]["git_rev"]
        == "c0ffee0123456789c0ffee0123456789c0ffee01"
    )
    # No revision means the default branch's head, recorded by its commit
    resp = post(
        {
            "path": "data/head.csv",
            "imported_from": {
                "git_repo_url": "https://github.com/a/b",
                "path": "h.csv",
            },
        }
    )
    assert resp.status_code == 200, resp.text
    assert (
        written[-1]["imported_from"]["git_rev"]
        == "c0ffee0123456789c0ffee0123456789c0ffee01"
    )
    # A branch or tag moves, so it can't be what's recorded; asked for, it
    # is resolved at fetch time and the commit it pointed at is written
    resp = post(
        {
            "path": "data/branch.csv",
            "imported_from": {
                "git_repo_url": "https://github.com/a/b",
                "git_ref": "main",
            },
        }
    )
    assert resp.status_code == 200, resp.text
    assert (
        written[-1]["imported_from"]["git_rev"]
        == "c0ffee0123456789c0ffee0123456789c0ffee01"
    )
    # A plain URL.
    resp = post(
        {
            "path": "data/url.csv",
            "imported_from": {"url": "https://example.org/d.csv"},
        }
    )
    assert resp.status_code == 200, resp.text
    assert written[-1]["imported_from"] == {"url": "https://example.org/d.csv"}
    # Data created here: needs a title and description, and the path has
    # to already exist, since nothing will fetch it.
    resp = post(
        {"path": "data/mine.csv", "created_by": [{"email": "me@x.edu"}]}
    )
    assert resp.status_code == 400
    resp = post(
        {
            "path": "data/mine.csv",
            "created_by": [{"email": "me@x.edu"}],
            "title": "Mine",
            "description": "Collected in the lab",
        }
    )
    # Not tracked by Git or DVC, so there is nothing to label.
    assert resp.status_code == 400
    assert "not tracked by Git or DVC" in resp.text
    resp = post(
        {
            "path": "data/mine.csv",
            "created_by": [{"email": "me@x.edu"}],
            "title": "Mine",
            "description": "Collected in the lab",
        },
        existing_path=True,
    )
    assert resp.status_code == 200, resp.text
    # One creator reads better as a mapping than a one-item list.
    assert written[-1]["created_by"] == {"email": "me@x.edu"}
    assert "imported_from" not in written[-1]
    # Produced by a stage: doesn't exist until the pipeline runs.
    resp = post(
        {
            "path": "data/derived.csv",
            "stage": "collect",
            "title": "Derived",
            "description": "From the pipeline",
        }
    )
    assert resp.status_code == 200, resp.text
    # Two sources at once is ambiguous provenance, which is worse than none.
    resp = post(
        {
            "path": "data/ambiguous.csv",
            "imported_from": {
                "doi": "10.1/x",
                "url": "https://example.org/x",
            },
        }
    )
    assert resp.status_code == 422
    # Collected here and imported from elsewhere can't both be true.
    resp = post(
        {
            "path": "data/both.csv",
            "created_by": [{"email": "me@x.edu"}],
            "imported_from": {"doi": "10.1/x"},
        }
    )
    assert resp.status_code == 422
    # The same path twice would make the entry ambiguous.
    resp = post(
        {
            "path": "data/url.csv",
            "imported_from": {"url": "https://example.org/again.csv"},
        }
    )
    assert resp.status_code == 400


def test_extract_project_zip(tmp_path) -> None:
    """Unpacking is confined to the target directory."""
    import io
    import zipfile

    from fastapi import HTTPException

    from app.api.routes.projects.core import _extract_project_zip

    def make_zip(entries: dict[str, str]) -> bytes:
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            for name, content in entries.items():
                z.writestr(name, content)
        return buf.getvalue()

    dest = tmp_path / "repo"
    dest.mkdir()
    _extract_project_zip(
        make_zip({"data/raw.csv": "a,b\n", "analyze.py": "print(1)\n"}),
        str(dest),
    )
    assert (dest / "data" / "raw.csv").read_text() == "a,b\n"
    assert (dest / "analyze.py").exists()
    # A zip of a project usually has one folder at the top; keeping it would
    # bury the project a level deeper than the user meant.
    nested = tmp_path / "nested"
    nested.mkdir()
    _extract_project_zip(
        make_zip({"my-project/README.md": "hi", "my-project/src/a.py": "x"}),
        str(nested),
    )
    assert (nested / "README.md").read_text() == "hi"
    assert (nested / "src" / "a.py").exists()
    assert not (nested / "my-project").exists()
    # Git's own data belongs to the repo that already exists.
    skipped = tmp_path / "skipped"
    skipped.mkdir()
    _extract_project_zip(
        make_zip({".git/config": "nope", "keep.txt": "yes"}), str(skipped)
    )
    assert not (skipped / ".git").exists()
    assert (skipped / "keep.txt").exists()
    # macOS resource forks are noise, not project files.
    mac = tmp_path / "mac"
    mac.mkdir()
    _extract_project_zip(
        make_zip({"__MACOSX/._x": "junk", "x": "real"}), str(mac)
    )
    assert not (mac / "__MACOSX").exists()
    # A zip naming a path outside the destination is refused outright: this
    # runs on our server, against a directory we control.
    escape = tmp_path / "escape"
    escape.mkdir()
    with pytest.raises(HTTPException) as excinfo:
        _extract_project_zip(
            make_zip({"../../escaped.txt": "pwned"}), str(escape)
        )
    assert excinfo.value.status_code == 400
    assert not (tmp_path.parent / "escaped.txt").exists()
    # Something that isn't a zip is a message, not a traceback.
    with pytest.raises(HTTPException) as excinfo:
        _extract_project_zip(b"not a zip at all", str(escape))
    assert excinfo.value.status_code == 400


def test_post_project_upload_validates_before_creating(
    client: TestClient, db: Session
) -> None:
    """A bad archive is refused before any project exists for it."""
    import io
    import zipfile

    suffix = uuid.uuid4().hex[:8]
    owner = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"upload-{suffix}@example.com",
            password="testpassword123",
            account_name=f"upload{suffix}",
            github_username=f"upload{suffix}",
        ),
    )
    headers = authentication_token_from_email(
        client=client, email=owner.email, db=db
    )
    url = "/projects/upload"

    def upload(name: str, content: bytes):
        with patch(
            "app.api.routes.projects.core.post_project"
        ) as post_project:
            resp = client.post(
                url,
                headers=headers,
                data={"title": "Uploaded", "name": name},
                files={"file": (f"{name}.zip", content, "application/zip")},
            )
        return resp, post_project

    def no_project(name: str) -> bool:
        return (
            db.exec(select(Project).where(Project.name == name)).first()
            is None
        )

    # Not a zip at all.
    name = f"notzip-{suffix}"
    resp, post_project = upload(name, b"this is not a zip archive")
    assert resp.status_code == 400, resp.text
    post_project.assert_not_called()
    assert no_project(name)
    # A zip naming a path outside the project.
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("../../escaped.txt", "pwned")
    name = f"escape-{suffix}"
    resp, post_project = upload(name, buf.getvalue())
    assert resp.status_code == 400, resp.text
    post_project.assert_not_called()
    assert no_project(name)
    # One whose members declare more than the unpacked cap allows.
    from app.api.routes.projects import core as core_mod

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("big.bin", "x")
    name = f"bomb-{suffix}"
    with patch.object(core_mod, "MAX_PROJECT_UNPACKED_BYTES", 0):
        resp, post_project = upload(name, buf.getvalue())
    assert resp.status_code == 400, resp.text
    post_project.assert_not_called()
    assert no_project(name)


def test_get_project_environments_stays_inside_repo(
    client: TestClient, tmp_path
) -> None:
    """Spec and lock reads stay in the clone, whatever calkit.yaml says."""
    # The repo is one directory under tmp_path, so tmp_path itself is what
    # a traversal lands in.
    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("not yours\n")
    (repo_dir / "pyproject.toml").write_text("[project]\n")
    (repo_dir / "uv.lock").write_text("version = 1\n")
    lock_dir = repo_dir / ".calkit" / "env-locks" / "py"
    lock_dir.mkdir(parents=True)
    (lock_dir / "linux-64.txt").write_text("numpy==2.0\n")
    # A symlink in the locks directory pointing out of the repo.
    (lock_dir / "osx-arm64.txt").symlink_to(secret)
    envs = {
        # Legitimate: spec in the repo, lock next to it.
        "main": {"kind": "uv", "path": "pyproject.toml"},
        # Legitimate directory of locks, one entry of which is a symlink out.
        "py": {"kind": "venv", "path": "requirements.txt"},
        # A Docker env named to make its lock "directory" the repo's parent.
        "../../..": {"kind": "docker", "image": "x"},
        # A spec path that is absolute and exists, plus the classic.
        "abs": {"kind": "uv", "path": str(secret)},
        "passwd": {"kind": "uv", "path": "/etc/passwd"},
        # A relative spec path climbing out of the repo.
        "climb": {"kind": "uv", "path": "../secret.txt"},
    }
    fake_project = SimpleNamespace(
        former_locations=[],
        path=None,
        owner_account_name="o",
        address="p",
        name="p",
        file_locks=[],
    )
    fake_repo = SimpleNamespace(working_dir=str(repo_dir))
    with (
        patch(
            "app.api.routes.projects.core.app.projects.get_project",
            return_value=fake_project,
        ),
        patch("app.api.routes.projects.core.get_repo", return_value=fake_repo),
        patch(
            "app.api.routes.projects.core.app.projects.get_ck_info_for_ref",
            return_value={"environments": envs},
        ),
    ):
        resp = client.get("/projects/o/p/environments")
    assert resp.status_code == 200, resp.text
    by_name = {e["name"]: e for e in resp.json()}
    assert by_name["main"]["file_content"] == "[project]\n"
    assert [lk["path"] for lk in by_name["main"]["locks"]] == ["uv.lock"]
    # Only the lock that's really in the repo is returned.
    assert [lk["path"] for lk in by_name["py"]["locks"]] == [
        ".calkit/env-locks/py/linux-64.txt"
    ]
    assert by_name["../../.."]["locks"] == []
    for name in ["abs", "passwd", "climb"]:
        assert by_name[name]["file_content"] is None, name
        assert by_name[name]["locks"] == [], name
    # Nothing anywhere in the response came from outside the clone.
    assert "not yours" not in resp.text
    assert "root:" not in resp.text


def test_push_dvc_cache_to_storage(tmp_path) -> None:
    """Every cached object is copied, directory outputs included."""
    import io as _io

    from app.api.routes.projects.core import _push_dvc_cache_to_storage
    from app.storage import ProjectStorage

    repo_dir = tmp_path / "repo"
    cache = repo_dir / ".dvc" / "cache" / "files" / "md5"
    (cache / "ab").mkdir(parents=True)
    (cache / "cd").mkdir(parents=True)
    (cache / "ab" / "cdef0123").write_bytes(b"file contents")
    # A directory output's listing is an object too, and a pointer to it
    # dangles without this.
    (cache / "cd" / "ef456789.dir").write_bytes(b'[{"md5": "abcdef0123"}]')
    written: dict[str, bytes] = {}

    class FakeFS:
        def open(self, path, mode="rb"):
            buf = _io.BytesIO()
            original_close = buf.close

            def close():
                written[path] = buf.getvalue()
                original_close()

            buf.close = close  # type: ignore[method-assign]
            return buf

    with patch("app.config.settings.ENVIRONMENT", "local"):
        count = _push_dvc_cache_to_storage(
            repo_dir=str(repo_dir),
            target=ProjectStorage(
                backend="s3", fs=FakeFS(), data_prefix="data"
            ),
            owner_name="someone",
            project_name="a-project",
        )
    assert count == 2
    assert sorted(p.split("/")[-2:] for p in written) == [
        ["ab", "cdef0123"],
        ["cd", "ef456789.dir"],
    ]
    assert list(written.values())[0] == b"file contents"
    # For HF, they're all added in one batch, under the project's folder
    hf = ProjectStorage(
        backend="hf",
        fs=None,
        data_prefix="buckets/someone/bucket",
        resource=SimpleNamespace(  # type: ignore[arg-type]
            bucket="someone/bucket", project_id=None
        ),
        token="hf-token",
    )
    with patch("huggingface_hub.HfApi") as api:
        count = _push_dvc_cache_to_storage(
            repo_dir=str(repo_dir),
            target=hf,
            owner_name="someone",
            project_name="a-project",
        )
    assert count == 2
    api.assert_called_once_with(token="hf-token")
    batch = api.return_value.batch_bucket_files
    batch.assert_called_once()
    assert batch.call_args.args == ("someone/bucket",)
    assert [dst for _, dst in batch.call_args.kwargs["add"]] == [
        "someone/a-project/files/md5/ab/cdef0123",
        "someone/a-project/files/md5/cd/ef456789.dir",
    ]
    # A repo with nothing in DVC has nothing to push, and that isn't an error.
    empty = tmp_path / "empty"
    empty.mkdir()
    fs = MagicMock()
    assert (
        _push_dvc_cache_to_storage(
            repo_dir=str(empty),
            target=ProjectStorage(backend="s3", fs=fs, data_prefix="data"),
            owner_name="a",
            project_name="b",
        )
        == 0
    )
    fs.open.assert_not_called()


def _set_identity(repo: git.Repo) -> None:
    """Give the repo a committer, which the test container lacks."""
    repo.git.config(["user.email", "test@example.com"])
    repo.git.config(["user.name", "Calkit Test"])


def _make_overleaf_repo(
    tmp_path, ck_info: dict, sync_info: dict | None = None
):
    """Build a Git repo standing in for a project's clone."""
    repo_dir = tmp_path / uuid.uuid4().hex[:8]
    os.makedirs(repo_dir)
    repo = git.Repo.init(path=repo_dir)
    _set_identity(repo)
    with open(repo_dir / "calkit.yaml", "w") as f:
        ryaml.dump(ck_info, f)
    if sync_info is not None:
        os.makedirs(repo_dir / ".calkit", exist_ok=True)
        with open(repo_dir / ".calkit" / "overleaf-sync.json", "w") as f:
            json.dump(sync_info, f)
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Initial commit"])
    return repo


def test_record_overleaf_links_and_lookup(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    _, other_headers = _make_owner_with_project(db, client)
    repo = _make_overleaf_repo(
        tmp_path,
        ck_info={
            "overleaf_sync": {
                "paper": {"url": "https://www.overleaf.com/project/ol111"},
                "poster": {"url": "https://www.overleaf.com/project/ol222"},
            }
        },
    )
    links = projects_module.record_overleaf_links(
        session=db, project=project, repo=repo
    )
    assert {link.path for link in links} == {"paper", "poster"}
    assert {link.overleaf_project_id for link in links} == {"ol111", "ol222"}
    # Re-recording is idempotent, and a link removed from calkit.yaml is
    # dropped from the index rather than lingering
    repo2 = _make_overleaf_repo(
        tmp_path,
        ck_info={
            "overleaf_sync": {
                "paper": {"url": "https://www.overleaf.com/project/ol333"}
            }
        },
    )
    links = projects_module.record_overleaf_links(
        session=db, project=project, repo=repo2
    )
    assert len(links) == 1
    assert links[0].path == "paper"
    assert links[0].overleaf_project_id == "ol333"
    stored = db.exec(
        select(OverleafLink).where(OverleafLink.project_id == project.id)
    ).all()
    assert len(stored) == 1
    # The owner can resolve the Overleaf project back to their project,
    # straight from the index
    resp = client.get(
        "/user/overleaf-syncs/ol333",
        headers=headers,
    )
    assert resp.status_code == 200
    data = resp.json()["links"]
    assert len(data) == 1
    assert data[0]["project_name"] == project.name
    assert data[0]["path"] == "paper"
    assert data[0]["current_user_access"] == "owner"
    # Where it's on GitHub, e.g., to open it in a Codespace
    assert data[0]["github_repo_url"] == project.git_repo_url
    # Any GitHub URL form project creation accepts gives the same repo
    for url in [
        "https://github.com/o/p",
        "https://www.github.com/o/p.git",
        "http://github.com/o/p/",
    ]:
        assert Project(git_repo_url=url).github_repo == "o/p"
    assert Project(git_repo_url="https://gitlab.com/o/p").github_repo is None
    # An unrelated user gets nothing back for the same private project
    resp = client.get(
        "/user/overleaf-syncs/ol333",
        headers=other_headers,
    )
    assert resp.status_code == 200
    assert resp.json()["links"] == []


def test_get_projects_min_access_level_write(
    client: TestClient, db: Session
) -> None:
    # A project the user owns, plus one owned by somebody else that they can
    # only read
    owned, headers = _make_owner_with_project(db, client)
    others, _ = _make_owner_with_project(db, client)
    others.is_public = True
    db.add(others)
    db.commit()
    suffix = uuid.uuid4().hex[:8]
    reader = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"reader-{suffix}@example.com",
            password="readerpassword123",
            account_name=f"reader{suffix}",
            github_username=f"reader{suffix}",
        ),
    )
    reader_headers = authentication_token_from_email(
        client=client, email=reader.email, db=db
    )

    def _list(headers: dict[str, str], **params):
        resp = client.get("/projects", params=params, headers=headers)
        assert resp.status_code == 200
        return {
            f"{p['owner_account_name']}/{p['name']}"
            for p in resp.json()["data"]
        }

    owned_spec = f"{owned.owner_account_name}/{owned.name}"
    others_spec = f"{others.owner_account_name}/{others.name}"
    # Reading lists the public project belonging to someone else; asking for
    # write access drops it, since a reader can't write to it
    assert others_spec in _list(reader_headers)
    assert others_spec not in _list(reader_headers, min_access_level="write")
    # An owner keeps their own project under either level
    assert owned_spec in _list(headers)
    assert owned_spec in _list(headers, min_access_level="write")
    # A read-level grant isn't enough, but a write-level one is
    db.add(
        UserProjectAccess(
            project_id=others.id, user_id=reader.id, role_id=ROLE_IDS["read"]
        )
    )
    db.commit()
    assert others_spec not in _list(reader_headers, min_access_level="write")
    access = db.exec(
        select(UserProjectAccess)
        .where(UserProjectAccess.project_id == others.id)
        .where(UserProjectAccess.user_id == reader.id)
    ).one()
    access.role_id = ROLE_IDS["write"]
    db.add(access)
    db.commit()
    assert others_spec in _list(reader_headers, min_access_level="write")
    # GitHub-derived access counts too, but only at write or better
    access.role_id = None
    access.github_access = "read"
    db.add(access)
    db.commit()
    assert others_spec not in _list(reader_headers, min_access_level="write")
    access.github_access = "admin"
    db.add(access)
    db.commit()
    assert others_spec in _list(reader_headers, min_access_level="write")
    # Anonymous callers can't ask for write access at all
    resp = client.get("/projects", params={"min_access_level": "write"})
    assert resp.status_code == 403


def test_get_projects_filters_by_github_repo(
    client: TestClient, db: Session
) -> None:
    project, headers = _make_owner_with_project(db, client)
    github_repo = project.git_repo_url.removeprefix("https://github.com/")
    resp = client.get(
        "/projects",
        params={"github_repo": github_repo},
        headers=headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["count"] == 1
    assert data["data"][0]["name"] == project.name
    # Matching is exact, so a repo whose name merely starts the same doesn't
    # come back
    resp = client.get(
        "/projects",
        params={"github_repo": f"{github_repo}-other"},
        headers=headers,
    )
    assert resp.status_code == 200
    assert resp.json()["count"] == 0


def test_post_reference_item_creates_missing_collection(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    repo_dir = tmp_path / uuid.uuid4().hex[:8]
    os.makedirs(repo_dir)
    repo = git.Repo.init(path=repo_dir)
    _set_identity(repo)
    with open(repo_dir / "calkit.yaml", "w") as f:
        ryaml.dump({}, f)
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Initial commit"])
    remote_dir = tmp_path / f"{uuid.uuid4().hex[:8]}-remote"
    git.Repo.init(path=remote_dir, bare=True)
    repo.git.remote(["add", "origin", str(remote_dir)])
    repo.git.push(["-u", "origin", repo.active_branch.name])
    url = (
        f"/projects/{project.owner_account_name}/"
        f"{project.name}/references/items"
    )
    with patch("app.api.routes.projects.core.get_repo", return_value=repo):
        resp = client.post(
            url,
            json={
                "path": "references.bib",
                "key": "thomas2026",
                "type": "article",
                "fields": {"title": "Reversing biodiversity decline"},
            },
            headers=headers,
        )
    assert resp.status_code == 200
    # The first reference in a project creates the collection rather than
    # failing because the .bib doesn't exist yet
    bib_path = repo_dir / "references.bib"
    assert bib_path.is_file()
    assert "thomas2026" in bib_path.read_text()
    ck_info = ryaml.load((repo_dir / "calkit.yaml").read_text())
    assert ck_info["references"] == [{"path": "references.bib"}]
    # A second reference lands in the collection that now exists, and
    # doesn't re-declare it
    with patch("app.api.routes.projects.core.get_repo", return_value=repo):
        resp = client.post(
            url,
            json={
                "path": "references.bib",
                "key": "smith2025",
                "type": "article",
                "fields": {"title": "Another paper"},
            },
            headers=headers,
        )
    assert resp.status_code == 200
    assert "smith2025" in bib_path.read_text()
    ck_info = ryaml.load((repo_dir / "calkit.yaml").read_text())
    assert ck_info["references"] == [{"path": "references.bib"}]


def test_post_project_document_and_label(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    repo_dir = tmp_path / uuid.uuid4().hex[:8]
    os.makedirs(repo_dir)
    repo = git.Repo.init(path=repo_dir)
    _set_identity(repo)
    with open(repo_dir / "calkit.yaml", "w") as f:
        f.write(
            "# Kept\nname: p\npublications:\n"
            "  - path: paper/paper.pdf\n    kind: report\n"
        )
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Initial commit"])
    remote_dir = tmp_path / f"{uuid.uuid4().hex[:8]}-remote"
    remote = git.Repo.init(path=remote_dir, bare=True)
    repo.git.remote(["add", "origin", str(remote_dir)])
    repo.git.push(["-u", "origin", repo.active_branch.name])
    url = f"/projects/{project.owner_account_name}/{project.name}/documents"
    with patch("app.api.routes.projects.core.get_repo", return_value=repo):
        # Each format gets its starter, committed and pushed
        for body in [
            {"path": "./drafts/main.tex", "title": "R&D", "description": "D"},
            {"path": "talk/talk.qmd", "title": "Talk"},
            {"path": "paper/doc.typ", "title": "Typst"},
            {
                "path": "jfm/main.tex",
                "title": "Flows",
                "kind": "journal-article",
                "template": "latex/jfm",
            },
            {"path": "notes/notes.md", "title": "Notes", "myst": True},
        ]:
            resp = client.post(url, json=body, headers=headers)
            assert resp.status_code == 200, resp.text
        assert resp.json()["path"] == "notes/notes.md"
        assert "\\title{R\\&D}" in (repo_dir / "drafts/main.tex").read_text()
        assert (repo_dir / "talk/talk.qmd").read_text().startswith("---\n")
        # Typst's comes with Calkit's library beside it, and a template's with
        # its files
        assert (repo_dir / "paper/calkit.typ").is_file()
        assert (repo_dir / "jfm/jfm.cls").is_file()
        assert (
            repo.head.commit.message.strip() == "Add document notes/notes.md"
        )
        assert remote.head.commit.hexsha == repo.head.commit.hexsha
        assert not repo.is_dirty(untracked_files=True)
        # The CLI's refusals come back as 400s with its message
        for body, message in [
            (
                {"path": "notes/x.docx", "title": "T"},
                "Unknown document format",
            ),
            ({"path": "drafts/main.tex", "title": "T"}, "already declared"),
            (
                {"path": "paper/paper.tex", "title": "T", "myst": True},
                "--myst",
            ),
            (
                {"path": "x/x.qmd", "title": "T", "template": "latex/jfm"},
                "No .qmd template",
            ),
        ]:
            resp = client.post(url, json=body, headers=headers)
            assert resp.status_code == 400, resp.text
            assert message in resp.json()["detail"]
        assert not repo.is_dirty(untracked_files=True)
        # Labeling moves an entry, keeping its fields, and validates the kind
        for body, status in [
            (
                {
                    "path": "nope.tex",
                    "category": "publication",
                    "kind": "report",
                },
                404,
            ),
            (
                {
                    "path": "drafts/main.tex",
                    "category": "publication",
                    "kind": "slides",
                },
                422,
            ),
            (
                {
                    "path": "drafts/main.tex",
                    "category": "publication",
                    "kind": "journal-article",
                },
                200,
            ),
            (
                {
                    "path": "talk/talk.qmd",
                    "category": "presentation",
                    "kind": "slides",
                },
                200,
            ),
        ]:
            resp = client.post(f"{url}/label", json=body, headers=headers)
            assert resp.status_code == status, resp.text
    ck_text = (repo_dir / "calkit.yaml").read_text()
    assert ck_text.startswith("# Kept\n")
    ck_info = ryaml.load(ck_text)
    # Each with a stage that builds it, but MyST without a myst.yml, so
    # none declared, being found by stage or, in notes/, folder, apart from
    # those labeled, which are declared by what their stage builds, e.g.,
    # a PDF, as they'd be exported, or Quarto's source, which builds no one
    # file
    assert "documents" not in ck_info
    assert ck_info["publications"][1] == {
        "path": "jfm/main.pdf",
        "title": "Flows",
        "kind": "journal-article",
        "stage": "jfm",
    }
    assert ck_info["publications"][2] == {
        "path": "drafts/main.pdf",
        "title": "R&D",
        "kind": "journal-article",
        "description": "D",
        "stage": "drafts",
    }
    assert ck_info["presentations"] == [
        {
            "path": "talk/talk.qmd",
            "title": "Talk",
            "kind": "slides",
            "stage": "talk",
        }
    ]
    assert sorted(ck_info["pipeline"]["stages"]) == [
        "drafts",
        "jfm",
        "paper",
        "talk",
    ]
    assert repo.head.commit.message.strip() == (
        "Label talk/talk.qmd as presentation (slides)"
    )
    assert remote.head.commit.hexsha == repo.head.commit.hexsha
    # A Markdown document's PDF export builds in a TeX Live environment
    # with pandoc, not on the machine
    (repo_dir / "README.md").write_text("# P\n\nText.\n")
    (repo_dir / "drafts" / "notes.md").write_text("# Notes\n")
    repo.git.add(["README.md", "drafts/notes.md"])
    repo.git.commit(["-m", "Add README"])
    with patch("app.api.routes.projects.core.get_repo", return_value=repo):
        for body, status, message in [
            ({"path": "README.md"}, 200, None),
            ({"path": "README.md"}, 400, "already exists"),
            # Beside a document whose stage is named for the folder
            ({"path": "drafts/notes.md"}, 200, None),
            ({"path": "drafts/main.tex"}, 422, "Markdown"),
            ({"path": "nope.md"}, 404, "not found"),
        ]:
            resp = client.post(f"{url}/pdf-export", json=body, headers=headers)
            assert resp.status_code == status, resp.text
            if message:
                assert message in resp.json()["detail"]
            elif status == 200:
                assert resp.json() == {
                    "stage": "drafts-2"
                    if "drafts" in body["path"]
                    else "readme"
                }
    ck_info = ryaml.load((repo_dir / "calkit.yaml").read_text())
    stage = ck_info["pipeline"]["stages"]["readme"]
    assert stage == {
        "kind": "markdown",
        "target_path": "README.md",
        "pdf": {"environment": stage["pdf"]["environment"]},
    }
    env = ck_info["environments"][stage["pdf"]["environment"]]
    assert env["kind"] == "texlive" and env["pandoc"]
    assert ck_info["pipeline"]["stages"]["drafts-2"]["target_path"] == (
        "drafts/notes.md"
    )
    assert repo.head.commit.message.strip() == (
        "Add PDF export for drafts/notes.md"
    )
    assert remote.head.commit.hexsha == repo.head.commit.hexsha
    assert not repo.is_dirty(untracked_files=True)
    # Quarto documents are found wherever they are, e.g., in a repo that was
    # just imported, apart from partials, hidden ones, and those listed
    # already, e.g., by what they're rendered to
    os.makedirs(repo_dir / "site" / "_drafts")
    for path, text in [
        ("manuscript.qmd", '---\ntitle: "My paper"\n---\n\nText.\n'),
        ("_partial.qmd", "Part\n"),
        ("site/about.qmd", "# About us\n"),
        ("site/_drafts/x.qmd", "X\n"),
        ("paper/paper.qmd", "Text\n"),
    ]:
        (repo_dir / path).write_text(text)
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Add Quarto documents"])
    with patch("app.api.routes.projects.core.get_repo", return_value=repo):
        for ref in [None, repo.head.commit.hexsha]:
            listed = client.get(
                url, params={"ref": ref} if ref else None, headers=headers
            ).json()
            assert [
                (d["path"], d["title"], d["detected"])
                for d in listed
                if d["path"].endswith(".qmd")
            ] == [
                ("manuscript.qmd", "My paper", True),
                ("site/about.qmd", "About us", True),
            ]
        # Labeling one declares it
        resp = client.post(
            f"{url}/label",
            json={
                "path": "manuscript.qmd",
                "category": "publication",
                "kind": "report",
            },
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        resp = client.post(
            f"{url}/label",
            json={
                "path": "_partial.qmd",
                "category": "publication",
                "kind": "report",
            },
            headers=headers,
        )
        assert resp.status_code == 404, resp.text
        listed = client.get(url, headers=headers).json()
        assert [d["path"] for d in listed if d["path"].endswith(".qmd")] == [
            "site/about.qmd"
        ]
    ck_info = ryaml.load((repo_dir / "calkit.yaml").read_text())
    assert ck_info["publications"][-1]["path"] == "manuscript.qmd"
    assert ck_info["publications"][-1]["title"] == "My paper"


def test_project_documents_access_and_repo_folder(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    base = f"/projects/{project.owner_account_name}/{project.name}"
    stranger = create_random_user(db)
    stranger_headers = authentication_token_from_email(
        client=client, email=stranger.email, db=db
    )
    reader = create_random_user(db)
    reader_headers = authentication_token_from_email(
        client=client, email=reader.email, db=db
    )
    db.add(
        UserProjectAccess(
            user_id=reader.id, project_id=project.id, role_id=ROLE_IDS["read"]
        )
    )
    # The project is a folder of its repo
    project.path = "sub"
    db.add(project)
    db.commit()
    repo_dir = tmp_path / uuid.uuid4().hex[:8]
    os.makedirs(repo_dir / "sub")
    repo = git.Repo.init(path=repo_dir)
    _set_identity(repo)
    (repo_dir / "README.md").write_text("Repo\n")
    (repo_dir / "sub" / "calkit.yaml").write_text("name: p\n")
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Initial commit"])
    remote_dir = tmp_path / f"{uuid.uuid4().hex[:8]}-remote"
    remote = git.Repo.init(path=remote_dir, bare=True)
    repo.git.remote(["add", "origin", str(remote_dir)])
    repo.git.push(["-u", "origin", repo.active_branch.name])
    outside = tmp_path / f"{uuid.uuid4().hex[:8]}-outside"
    outside.mkdir()
    (repo_dir / "sub" / "linked").symlink_to(outside)
    doc = {"path": "drafts/doc.typ", "title": "Doc"}
    label = {
        "path": "drafts/doc.typ",
        "category": "publication",
        "kind": "report",
    }
    with patch("app.api.routes.projects.core.get_repo", return_value=repo):
        # Reading a document's components takes read access, and creating
        # or labeling one, write access
        for kind in ["quarto", "typst", "myst"]:
            ext = {"quarto": "qmd", "typst": "typ", "myst": "md"}[kind]
            url = f"{base}/{kind}-components"
            body = {"path": f"a.{ext}", "sources": {f"a.{ext}": "Hi\n"}}
            assert client.post(url, json=body).status_code == 403
            resp = client.post(url, json=body, headers=stranger_headers)
            assert resp.status_code == 403
            resp = client.post(url, json=body, headers=reader_headers)
            assert resp.status_code == 200, resp.text
        for url, req in [
            (f"{base}/documents", doc),
            (f"{base}/documents/label", label),
        ]:
            assert client.post(url, json=req).status_code in (401, 403)
            for other in [stranger_headers, reader_headers]:
                resp = client.post(url, json=req, headers=other)
                assert resp.status_code == 403, resp.text
        # Documents are created and labeled in the project's folder
        resp = client.post(f"{base}/documents", json=doc, headers=headers)
        assert resp.status_code == 200, resp.text
        assert (repo_dir / "sub/drafts/doc.typ").is_file()
        assert (repo_dir / "sub/drafts/calkit.typ").is_file()
        assert not (repo_dir / "drafts").exists()
        # Found by its stage rather than declared, titled as it titles
        # itself, which labeling it declares
        ck_info = ryaml.load((repo_dir / "sub/calkit.yaml").read_text())
        assert "documents" not in ck_info
        listed = client.get(f"{base}/documents", headers=headers).json()
        assert [
            (d["path"], d["title"], d["stage"], d["detected"]) for d in listed
        ] == [("drafts/doc.typ", "Doc", "drafts", True)]
        resp = client.post(
            f"{base}/documents/label",
            json=label | {"path": "drafts/calkit.typ"},
            headers=headers,
        )
        assert resp.status_code == 404, resp.text
        resp = client.post(
            f"{base}/documents/label", json=label, headers=headers
        )
        assert resp.status_code == 200, resp.text
        ck_info = ryaml.load((repo_dir / "sub/calkit.yaml").read_text())
        assert ck_info["publications"] == [
            {
                "path": "drafts/doc.pdf",
                "title": "Doc",
                "kind": "report",
                "stage": "drafts",
            }
        ]
        # As are files saved from the editor
        resp = client.put(
            f"{base}/contents/notes/a.md",
            files={"file": ("a.md", b"Hi\n", "text/markdown")},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        assert (repo_dir / "sub/notes/a.md").read_text() == "Hi\n"
        assert "sub/notes/a.md" in repo.git.show(
            ["--name-only", "--format=", "HEAD"]
        )
        assert remote.head.commit.hexsha == repo.head.commit.hexsha
        # But nothing is written through a symlink out of the project, or
        # into Git's folder
        for refused in [
            {"path": "linked/doc.md", "title": "T"},
            {"path": ".git/doc.md", "title": "T"},
        ]:
            resp = client.post(
                f"{base}/documents", json=refused, headers=headers
            )
            assert resp.status_code == 400, resp.text
        resp = client.put(
            f"{base}/contents/linked/a.md",
            files={"file": ("a.md", b"Hi\n", "text/markdown")},
            headers=headers,
        )
        assert resp.status_code == 400, resp.text
        # The project's README is listed, not the repo's, with the stage
        # that exports it
        url = f"{base}/documents"
        listed = client.get(url, headers=reader_headers).json()
        assert "README.md" not in [d["path"] for d in listed]
        (repo_dir / "sub/README.md").write_text("# P\n")
        ck_info = ryaml.load((repo_dir / "sub/calkit.yaml").read_text())
        ck_info["pipeline"] = {
            "stages": {
                "readme": {
                    "kind": "markdown",
                    "target_path": "README.md",
                    "pdf": {"environment": "_system"},
                }
            }
        }
        with open(repo_dir / "sub/calkit.yaml", "w") as f:
            ryaml.dump(ck_info, f)
        repo.git.add(["-A"])
        repo.git.commit(["-m", "Export README"])
        listed = client.get(url, headers=reader_headers).json()
        readme = [d for d in listed if d["path"] == "README.md"]
        assert [(d["title"], d["stage"], d["detected"]) for d in readme] == [
            ("README", "readme", True)
        ]
    assert list(outside.iterdir()) == []
    assert not repo.is_dirty()


def test_get_user_overleaf_sync_scans_lazily(
    client: TestClient, db: Session, tmp_path
) -> None:
    project, headers = _make_owner_with_project(db, client)
    url = "/user/overleaf-syncs/54b68eff0ee71ad2767b704a"
    ck_info = {
        "overleaf_sync": {
            "paper2": {
                "url": "https://www.overleaf.com/project/54b68eff0ee71ad2767b704a"
            },
            "report": {
                "url": "https://www.overleaf.com/project/699f2a0fb20a38960a52bc26"
            },
        }
    }

    def _lookup(**params):
        # The scan reads calkit.yaml from GitHub rather than cloning, so a
        # stubbed response stands in for the repo; other tests' projects
        # indexed with the same link ask it for a permission, which is none
        with (
            patch(
                "app.projects.requests.get",
                return_value=SimpleNamespace(
                    status_code=200,
                    text=json.dumps(ck_info),
                    json=lambda: {
                        "permission": "none",
                        "id": 1,
                        "owner": {"id": 2},
                        "created_at": "2020-01-01T00:00:00Z",
                    },
                ),
            ),
            patch(
                "app.projects.app.users.get_github_token",
                return_value="gh-token",
            ),
        ):
            return client.get(url, params=params, headers=headers)

    # Nothing is indexed yet, so the lookup finds it by reading the project
    resp = _lookup()
    assert resp.status_code == 200
    data = resp.json()
    assert data["projects_scanned"] == 1
    assert [link["path"] for link in data["links"]] == ["paper2"]
    assert data["links"][0]["project_name"] == project.name
    # Both syncs declared in one calkit.yaml are indexed together, so the
    # second Overleaf project resolves without reading anything again
    resp = client.get(
        "/user/overleaf-syncs/699f2a0fb20a38960a52bc26",
        headers=headers,
    )
    assert resp.status_code == 200
    data = resp.json()
    assert data["projects_scanned"] == 0
    assert [link["path"] for link in data["links"]] == ["report"]
    # A second lookup is answered from the index, without scanning again
    resp = _lookup()
    assert resp.status_code == 200
    assert resp.json()["projects_scanned"] == 0
    # A project already scanned isn't re-read until the TTL lapses, so an
    # Overleaf project nobody syncs with doesn't cost a scan per lookup
    resp = client.get(
        "/user/overleaf-syncs/nonexistent",
        headers=headers,
    )
    assert resp.status_code == 200
    assert resp.json() == {
        "links": [],
        "projects_scanned": 0,
        "projects_remaining": 0,
    }
    # refresh re-reads regardless, for a link that was only just added
    resp = _lookup(refresh=True)
    assert resp.status_code == 200
    assert resp.json()["projects_scanned"] == 1


def test_patch_project_commits_title_and_description(
    client: TestClient, db: Session, tmp_path
) -> None:
    def load(rel: str) -> dict:
        return ryaml.load((repo_dir / rel).read_text())

    def pushed_head() -> str:
        return remote.commit(branch).hexsha

    project, headers = _make_owner_with_project(db, client)
    base = f"/projects/{project.owner_account_name}/{project.name}"
    repo_dir = tmp_path / uuid.uuid4().hex[:8]
    os.makedirs(repo_dir / "sub")
    repo = git.Repo.init(path=repo_dir)
    _set_identity(repo)
    ryaml.dump(
        {"title": "Old", "description": "Keep me"}, repo_dir / "calkit.yaml"
    )
    ryaml.dump({"title": "Sub"}, repo_dir / "sub" / "calkit.yaml")
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Initial commit"])
    remote_dir = tmp_path / f"{uuid.uuid4().hex[:8]}-remote"
    remote = git.Repo.init(path=remote_dir, bare=True)
    repo.git.remote(["add", "origin", str(remote_dir)])
    branch = repo.active_branch.name
    repo.git.push(["-u", "origin", branch])
    with patch("app.api.routes.projects.core.get_repo", return_value=repo):
        # A new title is committed to calkit.yaml and pushed, and the
        # description, not sent, is left alone
        resp = client.patch(base, headers=headers, json={"title": "New"})
        assert resp.status_code == 200, resp.text
        assert resp.json()["title"] == "New"
        assert load("calkit.yaml") == {
            "title": "New",
            "description": "Keep me",
        }
        assert repo.head.commit.message.strip() == "Update title"
        assert pushed_head() == repo.head.commit.hexsha
        # Sending the same values commits nothing
        head = repo.head.commit.hexsha
        resp = client.patch(
            base,
            headers=headers,
            json={"title": "New", "description": "Keep me"},
        )
        assert resp.status_code == 200, resp.text
        assert repo.head.commit.hexsha == head
        # Opening it to the public is kept on the hub, not committed
        resp = client.patch(
            base, headers=headers, json={"public_collab": "suggest"}
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["public_collab"] == "suggest"
        assert repo.head.commit.hexsha == head
        # An empty description removes it
        resp = client.patch(base, headers=headers, json={"description": ""})
        assert resp.status_code == 200, resp.text
        assert load("calkit.yaml") == {"title": "New"}
        assert repo.head.commit.message.strip() == "Update description"
        # A project in a folder edits that folder's calkit.yaml, not the root's
        project.path = "sub"
        db.add(project)
        db.commit()
        resp = client.patch(base, headers=headers, json={"title": "Sub 2"})
        assert resp.status_code == 200, resp.text
        assert load("sub/calkit.yaml") == {"title": "Sub 2"}
        assert load("calkit.yaml") == {"title": "New"}
        assert pushed_head() == repo.head.commit.hexsha
        # A push the repo refuses, e.g., to a protected branch, is a clear
        # refusal, with the commit dropped, rather than a server error
        head = repo.head.commit.hexsha
        with patch(
            "app.api.routes.projects.core.push_and_expire",
            side_effect=git.GitCommandError("push", 1),
        ):
            resp = client.patch(base, headers=headers, json={"title": "No"})
        assert resp.status_code == 409, resp.text
        assert "refused the push" in resp.json()["detail"]
        assert repo.head.commit.hexsha == head
        # A folder that's gone from the checkout, or is a symlink, is a 404
        project.path = "gone"
        db.add(project)
        db.commit()
        resp = client.patch(base, headers=headers, json={"title": "Gone"})
        assert resp.status_code == 404, resp.text
        os.symlink(tmp_path, repo_dir / "link")
        project.path = "link"
        db.add(project)
        db.commit()
        resp = client.patch(base, headers=headers, json={"title": "Link"})
        assert resp.status_code == 404, resp.text


def test_project_storage_follows_project(
    client: TestClient,
    db: Session,
    superuser_token_headers: dict[str, str],
) -> None:
    project, headers = _make_owner_with_project(db, client)
    base = f"/projects/{project.owner_account.name}/{project.name}"
    project_id = project.id
    # A project in a folder of the same repo, which is public or private
    # with the rest of it
    neighbor = Project(
        name=f"{project.name}-demo",
        title="Demo",
        git_repo_url=project.git_repo_url,
        path="examples/demo",
        owner_account_id=project.owner_account_id,
    )
    db.add(neighbor)
    db.commit()
    neighbor_id = neighbor.id
    neighbor_base = f"/projects/{project.owner_account.name}/{neighbor.name}"
    # Its buckets change visibility with it, before GitHub does
    github = SimpleNamespace(status_code=200, text="")
    with (
        patch("app.users.get_github_token", return_value="gh-token"),
        patch(
            "app.api.routes.projects.core.requests.patch",
            return_value=github,
        ) as gh_patch,
        patch("app.storage.set_project_bucket_visibility") as set_visibility,
    ):
        # Set for the whole repo, so not from a project in a folder of it
        response = client.patch(
            neighbor_base, headers=headers, json={"is_public": True}
        )
        assert response.status_code == 409, response.text
        assert project.name in response.json()["detail"]
        gh_patch.assert_not_called()
        response = client.patch(
            base, headers=headers, json={"is_public": True}
        )
        assert response.status_code == 200, response.text
        assert set_visibility.call_args.args[2] is True
        gh_patch.assert_called_once()
        db.expire_all()
        assert db.get(Project, neighbor_id).is_public
        # Not just a title change, or a visibility it already has
        with (
            patch("app.api.routes.projects.core.get_repo"),
            patch(
                "app.projects.get_ck_info_from_repo",
                return_value={"title": "New title"},
            ),
        ):
            client.patch(base, headers=headers, json={"title": "New title"})
        client.patch(base, headers=headers, json={"is_public": True})
        set_visibility.assert_called_once()
        # A bucket that can't be reached stops GitHub changing too
        set_visibility.side_effect = app.storage.UnreachableStorageError(
            SimpleNamespace(bucket="someone/proj")  # type: ignore[arg-type]
        )
        gh_patch.reset_mock()
        response = client.patch(
            base, headers=headers, json={"is_public": False}
        )
        assert response.status_code == 409
        assert "someone/proj" in response.json()["detail"]
        gh_patch.assert_not_called()
        # If GitHub fails, the buckets go back
        set_visibility.side_effect = None
        set_visibility.reset_mock()
        github.status_code = 500
        response = client.patch(
            base, headers=headers, json={"is_public": False}
        )
        assert response.status_code == 500
        assert [c.args[2] for c in set_visibility.call_args_list] == [
            False,
            True,
        ]
        db.expire_all()
        project_after = db.get(Project, project_id)
        assert project_after is not None and project_after.is_public
        # Including when GitHub can't be reached
        set_visibility.reset_mock()
        gh_patch.side_effect = ConnectionError("GitHub down")
        response = client.patch(
            base, headers=headers, json={"is_public": False}
        )
        assert response.status_code == 502
        assert [c.args[2] for c in set_visibility.call_args_list] == [
            False,
            True,
        ]
        gh_patch.side_effect = None
        # A bucket failing partway puts the others back, before GitHub
        set_visibility.reset_mock()
        gh_patch.reset_mock()
        set_visibility.side_effect = [RuntimeError("HF down"), 1]
        response = client.patch(
            base, headers=headers, json={"is_public": False}
        )
        assert response.status_code == 502
        assert [c.args[2] for c in set_visibility.call_args_list] == [
            False,
            True,
        ]
        gh_patch.assert_not_called()
        set_visibility.side_effect = None
        db.expire_all()
        project_after = db.get(Project, project_id)
        assert project_after is not None and project_after.is_public
        # Once private, GitHub is asked again about those it said could read,
        # which may only have been since anyone could
        github.status_code = 200
        user_ids = {}
        for level in ["read", "write"]:
            user = create_random_user(db)
            user_ids[level] = user.id
            db.add(
                UserProjectAccess(
                    user_id=user.id, project_id=project_id, github_access=level
                )
            )
        db.commit()
        response = client.patch(
            base, headers=headers, json={"is_public": False}
        )
        assert response.status_code == 200, response.text
        db.expire_all()
        project_after = db.get(Project, project_id)
        assert project_after is not None and not project_after.is_public
        kept = {
            level
            for level, user_id in user_ids.items()
            if db.get(UserProjectAccess, (user_id, project_id)) is not None
        }
        assert kept == {"write"}
    # Its subprojects, nested under it, go with it, while a project that
    # only shares its repo stays
    figs = Project(
        subproject_name="figs",
        title="Figures",
        git_repo_url=project.git_repo_url,
        path="figs",
        owner_account_id=project.owner_account_id,
        superproject_id=project_id,
    )
    db.add(figs)
    db.commit()
    panel = Project(
        subproject_name="panel",
        title="Panel",
        git_repo_url=project.git_repo_url,
        path="figs/panel",
        owner_account_id=project.owner_account_id,
        superproject_id=figs.id,
    )
    db.add(panel)
    db.commit()
    nested_ids = [figs.id, panel.id]
    # Deleting it deletes its storage only when asked, and if that fails,
    # the project stays so it can be tried again
    with patch("app.storage.delete_project_objects") as delete_objects:
        delete_objects.side_effect = RuntimeError("HF down")
        response = client.delete(
            f"/projects/{project_id}",
            headers=headers,
            params={"delete_hub_storage": True},
        )
        assert response.status_code == 502
        db.expire_all()
        assert db.get(Project, project_id) is not None
        delete_objects.side_effect = None
        delete_objects.reset_mock()
        with patch("app.api.routes.projects.core.mixpanel") as mp:
            response = client.delete(
                f"/projects/{project_id}",
                headers=headers,
                params={"delete_hub_storage": True},
            )
        assert response.status_code == 200
        delete_objects.assert_called_once()
        assert mp.user_deleted_project.call_args.kwargs == {
            "delete_hub_storage": True,
            "n_external_storage": 0,
        }
        db.expire_all()
        assert db.get(Project, project_id) is None
        assert all(db.get(Project, i) is None for i in nested_ids)
        assert db.get(Project, neighbor_id) is not None
    db.delete(db.get(Project, neighbor_id))
    db.commit()
    other, headers = _make_owner_with_project(db, client)
    with patch("app.storage.delete_project_objects") as delete_objects:
        response = client.delete(
            f"/projects/{other.owner_account.name}/{other.name}",
            headers=headers,
        )
        assert response.status_code == 200
        delete_objects.assert_not_called()
    # A superuser can delete anyone's, but nobody else can
    _, other_headers = _make_owner_with_project(db, client)
    for by_id in (True, False):
        theirs, _ = _make_owner_with_project(db, client)
        theirs_id = theirs.id
        url = (
            f"/projects/{theirs_id}"
            if by_id
            else f"/projects/{theirs.owner_account.name}/{theirs.name}"
        )
        assert client.delete(url, headers=other_headers).status_code == 403
        db.expire_all()
        assert db.get(Project, theirs_id) is not None
        response = client.delete(url, headers=superuser_token_headers)
        assert response.status_code == 200, response.text
        db.expire_all()
        assert db.get(Project, theirs_id) is None


def test_make_comment_issue_footer() -> None:
    project = SimpleNamespace(
        github_repo="someone/repo",
        former_locations=[],
        path="paper-project",
        owner_account_name="someone",
        name="paper",
    )
    sha = "0123456789abcdef0123456789abcdef01234567"
    # A thread in a LaTeX source links to its line at the commit
    footer = make_comment_issue_footer(
        project,  # type: ignore[arg-type]
        "paper/main.pdf",
        sha,
        source_path="paper/main.tex",
        line=42,
        comment_id="abc",
    )
    assert (
        "At [`paper/main.tex` line 42](https://github.com/someone/repo/blob/"
        f"{sha}/paper-project/paper/main.tex#L42) in `0123456`." in footer
    )
    assert "<!-- calkit-comment\n" in footer
    # Named with its hub, as calkit.yaml names one
    hub = urlsplit(settings.frontend_host).netloc
    assert f"project: {hub}/someone/paper\n" in footer
    assert "path: paper/main.pdf\n" in footer
    assert f"rev: {sha}\n" in footer
    assert "source: paper/main.tex\nline: 42\n" in footer
    assert "comment_id: abc\n-->" in footer
    # A comment on a PDF page, in a project at the root of its repo
    project.path = None
    footer = make_comment_issue_footer(
        project,  # type: ignore[arg-type]
        "paper/main.pdf",
        sha,
        page=3,
    )
    assert f"/blob/{sha}/paper/main.pdf) in" in footer
    assert "`paper/main.pdf`, page 3" in footer
    assert "page: 3\n" in footer
    assert "source:" not in footer
    # Without GitHub or a commit, only the fields
    project.github_repo = None
    footer = make_comment_issue_footer(
        project,  # type: ignore[arg-type]
        "paper/main.pdf",
        None,
    )
    assert footer.startswith("<!-- calkit-comment\n")
    assert "rev:" not in footer


def test_moved_projects_at_old_refs(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    from app.api.routes.projects.releases import _hash_share_token

    root, headers = _make_owner_with_project(db, client)
    owner_name = root.owner_account_name
    repo_dir = tmp_path / "repo"
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    git.Repo.init(tmp_path / "origin.git", bare=True)
    repo.create_remote("origin", str(tmp_path / "origin.git"))

    def set_subprojects(*paths: str) -> None:
        text = "name: root\ntitle: Root\nsubprojects:\n"
        text += "".join(f"  - path: {p}\n" for p in paths)
        (repo_dir / "calkit.yaml").write_text(text)

    def write(folder: str, who: str) -> None:
        # Named after its folder, whichever project that has
        (repo_dir / folder).mkdir(exist_ok=True)
        for name, text in {
            "calkit.yaml": (
                f"name: {folder}\ntitle: Paper {who}\npipeline:\n  stages:\n"
                "    build:\n      kind: latex\n"
                "      target_path: paper.tex\n      environment: tex\n"
            ),
            "paper.tex": f"\\documentclass{{article}}\n{who} text\n",
            f"{who}.py": f"print('{who}')\n",
            "dvc.yaml": f"stages:\n  stage-{who}:\n    cmd: echo {who}\n",
        }.items():
            (repo_dir / folder / name).write_text(text)

    def push() -> str:
        repo.git.add(["-A"])
        repo.git.commit(["-m", "Change"])
        repo.git.push(["origin", "HEAD"])
        projects_module.sync_repo_projects(session=db, project=root, repo=repo)
        db.expire_all()
        return repo.head.commit.hexsha

    def get_id(name: str) -> uuid.UUID:
        project = projects_module.find_project(
            db, owner_name, f"{root.address}~{name}", former=False
        )
        assert project is not None
        return project.id

    set_subprojects("exp-1", "exp-2")
    write("exp-1", "ppp")
    write("exp-2", "qqq")
    first_sha = push()
    repo.git.push(["origin", "HEAD:refs/heads/draft"])
    p_id, q_id = get_id("exp-1"), get_id("exp-2")
    release = Release(
        project_id=p_id,
        created_by_user_id=root.owner_account.user_id,
        name="v1",
        kind="publication",
        path="paper.tex",
        git_rev=first_sha,
        public=False,
    )
    db.add(release)
    db.flush()
    token = uuid.uuid4().hex
    db.add(
        ReleaseShareToken(
            release_id=release.id,
            created_by_user_id=root.owner_account.user_id,
            token_hash=_hash_share_token(token),
            permission="view",
        )
    )
    db.commit()
    base = f"/projects/{owner_name}/{root.address}"
    core = "app.api.routes.projects"

    def get(path: str, **params: str) -> dict[str, Any]:
        resp = client.get(f"{base}~{path}", params=params, headers=headers)
        assert resp.status_code == 200, resp.text
        return dict(resp.json())

    def get_text(data: dict[str, Any]) -> str:
        return base64.b64decode(data["content"]).decode()

    with (
        patch(f"{core}.core.get_repo", return_value=repo),
        patch(f"{core}.releases.get_repo", return_value=repo),
        patch(f"{core}.latex_comments.get_repo", return_value=repo),
    ):
        # Statuses and diagrams are cached by address, which changes hands
        assert "stage-qqq" in get("exp-2/pipeline", ref=first_sha)["mermaid"]
        # One moved out of its folder, then the other into it
        repo.git.mv("exp-2", "exp-3")
        set_subprojects("exp-1", "exp-3")
        write("exp-3", "qqq")
        push()
        repo.git.mv("exp-1", "exp-2")
        set_subprojects("exp-2", "exp-3")
        write("exp-2", "ppp")
        push()
        assert get_id("exp-2") == p_id and get_id("exp-3") == q_id
        for name, who in [("exp-2", "ppp"), ("exp-3", "qqq")]:
            for ref in ("HEAD", first_sha, "origin/draft"):
                data = get(f"{name}/contents/paper.tex", ref=ref)
                assert f"{who} text" in get_text(data)
                data = get(f"{name}/pipeline", ref=ref)
                assert list(data["dvc_stages"]) == [f"stage-{who}"]
                assert set(data["stage_statuses"]) == {f"stage-{who}"}
                assert f"stage-{who}" in data["mermaid"]
        # What was released of it is what's shared
        resp = client.get(
            f"{base}~exp-2/releases/v1/content", params={"token": token}
        )
        assert resp.status_code == 200, resp.text
        assert "ppp text" in get_text(resp.json())
        # A comment on a branch from before goes in its folder there
        resp = client.post(
            f"{base}~exp-2/latex-comments",
            json={"path": "paper.pdf", "ref": "draft", "comment": "Why?"},
            headers=headers,
        )
        assert resp.status_code == 200, resp.text
        repo.git.fetch("origin")
        changed = repo.git.diff(["--name-only", first_sha, "origin/draft"])
        assert changed == "exp-1/paper.tex"
    # One that's no longer a subproject isn't found through its old
    # superproject, whose storage that address is taken to be
    assert client.get(f"{base}~exp-1", headers=headers).status_code == 200
    p = db.get_one(Project, p_id)
    p.superproject_id = p.subproject_name = None
    p.name = f"own-{uuid.uuid4().hex[:8]}"
    db.add(p)
    db.commit()
    assert client.get(f"{base}~exp-1", headers=headers).status_code == 404
    db.delete(release)
    for project_id in (p_id, q_id, root.id):
        db.delete(db.get_one(Project, project_id))
    db.commit()


def test_imported_files_follow_source_access(
    client: TestClient, db: Session, tmp_path: Path
) -> None:
    from fsspec.implementations.memory import (  # type: ignore[import-untyped]
        MemoryFileSystem,
    )
    from PIL import Image

    from app.git import get_repo_tree_for_ref
    from app.storage import ProjectStorage

    source, owner_headers = _make_owner_with_project(db, client)
    owner_name = source.owner_account.name
    # A public project of the same owner, with a figure, a table, and a
    # result from the private one
    project = Project(
        name=f"public-{uuid.uuid4().hex[:8]}",
        title="Public",
        git_repo_url=f"https://github.com/{owner_name}/public",
        owner_account_id=source.owner_account_id,
        is_public=True,
    )
    db.add(project)
    db.commit()
    reader_project, reader_headers = _make_owner_with_project(db, client)
    other_project, other_headers = _make_owner_with_project(db, client)
    reader = reader_project.owner
    assert isinstance(reader, User)
    source_owner = source.owner
    assert isinstance(source_owner, User)
    other = other_project.owner
    assert isinstance(other, User)
    # Access to the public project doesn't give any to the source
    db.add_all(
        [
            UserProjectAccess(
                user_id=reader.id,
                project_id=source.id,
                role_id=ROLE_IDS["read"],
            ),
            UserProjectAccess(
                user_id=other.id,
                project_id=project.id,
                role_id=ROLE_IDS["write"],
            ),
        ]
    )
    db.commit()
    png = io.BytesIO()
    Image.new("RGB", (8, 8), "red").save(png, format="PNG")
    files = {
        "figures/wake.png": png.getvalue(),
        # More than one is read on worker threads
        "figures/power.png": png.getvalue(),
        "tables/runs.csv": b"a,b\n1,2\n",
        "tables/cited.csv": b"a,b\n3,4\n",
        "results/summary.json": b'{"speedup": 42}',
    }
    repo = git.Repo.init(tmp_path)
    storage = ProjectStorage(
        backend="s3", fs=MemoryFileSystem(), data_prefix=f"/{project.name}"
    )
    for path, content in files.items():
        md5 = hashlib.md5(content).hexdigest()
        storage.fs.pipe(
            storage.make_project_path(
                owner_name, source.address, f"files/md5/{md5[:2]}/{md5[2:]}"
            ),
            content,
        )
        out = {
            "md5": md5,
            "size": len(content),
            "hash": "md5",
            "push": False,
            "remote": f"calkit:{owner_name}/{source.name}",
        }
        pointer = tmp_path / f"{path}.dvc"
        pointer.parent.mkdir(exist_ok=True)
        # A pipeline's outputs can be imported too
        if path == "figures/power.png":
            stage = {"cmd": "calkit import", "outs": [{"path": path} | out]}
            (tmp_path / "dvc.lock").write_text(
                json.dumps({"schema": "2.0", "stages": {"import": stage}})
            )
            continue
        pointer.write_text(
            json.dumps({"outs": [{"path": pointer.stem} | out]})
        )
    (tmp_path / "calkit.yaml").write_text(
        """
figures:
  - path: figures/wake.png
    title: Wake
  - path: figures/power.png
    title: Power
tables:
  - path: tables/runs.csv
    title: Runs
  - path: tables/conflicted.csv
    title: Conflicted
  - path: tables/linked.csv
    title: Linked
results:
  - path: results/summary.json
    title: Summary
questions:
  - question: How much faster is it?
    answer: It's {speedup} times faster
    evidence:
      - kind: value
        path: results/summary.json
        key: speedup
      - kind: table
        path: ./tables/cited.csv
"""
    )
    # A pointer that can't be read doesn't hide the other tables
    (tmp_path / "tables" / "linked.csv.dvc").symlink_to("/etc/hosts")
    (tmp_path / "tables" / "conflicted.csv.dvc").write_text(
        "outs:\n<<<<<<< HEAD\n- md5: a\n=======\n- md5: b\n>>>>>>> other\n"
    )
    repo.git.add("-A")
    repo.git.commit(["-m", "Import files"])
    # Paths in calkit.yaml may not be normalized
    assert projects_module.get_file_import_sources(
        get_repo_tree_for_ref(repo, "HEAD"),
        "./tables/cited.csv",
        {},
    ) == [(owner_name, source.name)]
    url = f"/projects/{owner_name}/{project.name}"
    # A link anyone can read the source with, and a release of the public
    # project, which has a link of its own
    link = ProjectAccessLink(
        project_id=source.id,
        token_hash=hash_refresh_token("source-link"),
        identity="anyone",
    )
    release = Release(
        project_id=project.id,
        created_by_user_id=reader.id,
        name="v1",
        kind="project",
        git_rev=repo.head.commit.hexsha,
    )
    figure_release = Release(
        project_id=project.id,
        created_by_user_id=reader.id,
        name="wake",
        kind="figure",
        path="figures/wake.png",
        git_rev=repo.head.commit.hexsha,
    )
    db.add_all([link, release, figure_release])
    db.commit()
    db.add_all(
        [
            ProjectPartAccess(
                project_id=source.id, link_id=link.id, action="view"
            ),
            ReleaseShareToken(
                release_id=release.id,
                created_by_user_id=source_owner.id,
                token_hash=hashlib.sha256(b"release-link").hexdigest(),
            ),
            ReleaseShareToken(
                release_id=figure_release.id,
                created_by_user_id=source_owner.id,
                token_hash=hashlib.sha256(b"figure-link").hexdigest(),
            ),
        ]
    )
    db.commit()
    cached: dict[str, Any] = {}
    with (
        patch("app.api.routes.projects.core.get_repo", return_value=repo),
        patch("app.api.routes.projects.releases.get_repo", return_value=repo),
        patch("app.api.routes.projects.datasets.get_repo", return_value=repo),
        patch("app.storage.get_internal_storage", return_value=storage),
        patch(
            "app.projects.get_project_object_url",
            return_value="https://signed",
        ),
        patch.object(projects_module, "_resolve_github_collaborator_access"),
        patch("app.cache.get_json", side_effect=cached.get),
        patch("app.cache.set_json", side_effect=cached.__setitem__),
    ):
        # Those who can read the source come first, so anything cached from
        # their views would show up in the others'
        for headers, can_read in [
            (owner_headers, True),
            (reader_headers, True),
            ({"X-Access-Link-Token": "source-link"}, True),
            (other_headers, False),
            ({}, False),
        ]:

            def get(route: str, /, **params: Any) -> Any:
                response = client.get(
                    f"{url}/{route}", headers=headers, params=params
                )
                assert response.status_code == 200, response.text
                return response.json()

            for path, content in files.items():
                item = get(f"contents/{path}")
                assert item["path"] == path
                assert (item["url"] is not None) == can_read
                assert item["content"] == (
                    base64.b64encode(content).decode() if can_read else None
                )
            with patch.object(
                projects_module,
                "get_project",
                side_effect=projects_module.get_project,
            ) as get_project:
                figures = get("figures", thumbnails=True)["items"]
            assert len(figures) == 2
            for figure in figures:
                assert bool(figure.get("thumbnail")) == can_read
                assert (figure.get("url") is not None) == can_read
            # Access to the source is only worked out once
            assert [
                c.kwargs["project_name"] for c in get_project.call_args_list
            ] == [project.name, source.name]
            for figure in get("figures")["items"]:
                assert (figure["content"] is not None) == can_read
            # A release shows what its viewer can read, unless it's shared
            # with a link, which shows what whoever made that can
            for route, params in [
                ("releases/v1/contents", {"path": "figures/wake.png"}),
                ("releases/wake/content", {}),
            ]:
                item = get(route, **params)
                assert (item["url"] is not None) == can_read
                token = "figure-link" if "wake" in route else "release-link"
                item = get(route, token=token, **params)
                assert item["url"] is not None
            response = client.get(
                f"{url}/dataset-csv/tables/runs.csv", headers=headers
            )
            assert (response.status_code == 200) == can_read, response.text
            for params in [{}, {"ref": repo.head.commit.hexsha}]:
                shown_tables = {
                    posixpath.normpath(t["path"]): t["content"] is not None
                    for t in get("tables", **params)
                }
                assert shown_tables == {
                    "tables/runs.csv": can_read,
                    "tables/cited.csv": can_read,
                    "tables/conflicted.csv": False,
                    "tables/linked.csv": False,
                }
            (question,) = get("questions")
            assert question["answer"] == (
                "It's 42 times faster"
                if can_read
                else "It's {speedup} times faster"
            )
    assert not any("figthumb" in key for key in cached)


def test_delete_subproject_storage(client: TestClient, db: Session) -> None:
    def add_nested(name: str, path: str | None) -> Project:
        nested = Project(
            subproject_name=name,
            title=name,
            git_repo_url=(
                project.git_repo_url
                if path
                else f"https://github.com/someone/{name}"
            ),
            path=path,
            owner_account_id=project.owner_account_id,
            superproject_id=project.id,
        )
        db.add(nested)
        db.commit()
        return nested

    project, headers = _make_owner_with_project(db, client)
    owner_name = project.owner_account.name
    # A folder's files are its superproject's, so they always stay, and a
    # submodule's are only deleted by someone who can write to its repo
    for by_id in (True, False):
        for name, path, access, status_code, deleted in [
            ("figs", "figs", None, 200, False),
            ("solver", None, None, 403, False),
            ("solver", None, "read", 403, False),
            ("solver", None, "write", 200, True),
        ]:
            nested = projects_module.find_project(
                db, owner_name, f"{project.name}~{name}"
            ) or add_nested(name, path)
            nested_id = nested.id
            url = (
                f"/projects/{nested_id}"
                if by_id
                else f"/projects/{owner_name}/{nested.address}"
            )

            def set_access(session: Any, project: Project, user: Any) -> None:
                project.current_user_access = access  # type: ignore[assignment]

            with (
                patch("app.storage.delete_project_objects") as delete_objects,
                patch.object(
                    projects_module,
                    "_resolve_github_collaborator_access",
                    side_effect=set_access,
                ),
                patch("app.github.repo_is_public", return_value=False),
            ):
                response = client.delete(
                    url, headers=headers, params={"delete_hub_storage": True}
                )
            assert response.status_code == status_code, response.text
            assert delete_objects.called == deleted
            db.expire_all()
            assert (db.get(Project, nested_id) is None) == (status_code == 200)
    # One renamed is read at its old address, but not deleted there
    renamed = add_nested("new-name", "new-name")
    db.add(
        ProjectFormerLocation(
            project_id=renamed.id,
            superproject_id=project.id,
            subproject_name="old-name",
            path="old-name",
        )
    )
    db.commit()
    url = f"/projects/{owner_name}/{project.name}~old-name"
    response = client.get(url, headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["name"] == f"{project.name}~new-name"
    assert response.json()["former_paths"] == ["old-name"]
    response = client.delete(url, headers=headers)
    assert response.status_code == 404, response.text
    # Taking it off the hub without its files only takes owning the project
    nested_id = add_nested("solver", None).id
    response = client.delete(f"/projects/{nested_id}", headers=headers)
    assert response.status_code == 200, response.text
