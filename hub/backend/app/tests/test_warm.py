"""Tests for warming projects."""

import uuid

import pytest
from sqlmodel import Session

import app.git
import app.github
import app.warm
from app import users
from app.models import Project, UserCreate


def test_warm_project_needs_access(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    suffix = uuid.uuid4().hex[:8]
    owner = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"warm{suffix}@example.com",
            password="testpassword123",
            account_name=f"warm{suffix}",
            github_username=f"warm{suffix}",
        ),
    )
    parent = Project(
        name="paper",
        title="Paper",
        git_repo_url=f"https://github.com/warm{suffix}/paper",
        owner_account_id=owner.account.id,
    )
    db.add(parent)
    db.commit()
    # Someone else's private repo, listed as a submodule, which the hub
    # would clone with its own credentials
    secret = Project(
        subproject_name="secret",
        title="secret",
        git_repo_url=f"https://github.com/other{suffix}/secret",
        owner_account_id=owner.account.id,
        superproject_id=parent.id,
    )
    db.add(secret)
    db.commit()
    monkeypatch.setattr(app.github, "repo_is_public", lambda repo: False)
    cloned = []
    monkeypatch.setattr(
        app.git, "get_repo", lambda **kwargs: cloned.append(kwargs)
    )
    result = app.warm.warm_project(owner.account.name, "paper~secret")
    assert result == {
        "project": f"warm{suffix}/paper~secret",
        "unreadable": True,
    }
    assert cloned == []
    db.delete(secret)
    db.delete(parent)
    db.commit()


def test_warm_indexes_overleaf_links(monkeypatch: pytest.MonkeyPatch) -> None:
    import app.projects

    # Warming a project records which Overleaf projects it syncs with, read
    # from the checkout it already has
    steps = dict(app.warm._steps())
    assert "overleaf-links" in steps
    repo, project, session = object(), Project(name="paper"), object()
    recorded = []
    monkeypatch.setattr(app.git, "get_repo", lambda **kwargs: repo)
    monkeypatch.setattr(
        app.projects,
        "record_overleaf_links",
        lambda **kwargs: recorded.append(kwargs),
    )
    steps["overleaf-links"](project, None, session)  # type: ignore[arg-type]
    assert recorded == [{"session": session, "project": project, "repo": repo}]
