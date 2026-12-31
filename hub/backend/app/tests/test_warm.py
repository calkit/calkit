"""Tests for warming projects."""

import uuid

import pytest
import sqlalchemy
from sqlmodel import Session

import app.git
import app.github
import app.projects
import app.tasks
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


def test_warm_follows_moved_folder(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    suffix = uuid.uuid4().hex[:8]
    owner = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"moved{suffix}@example.com",
            password="testpassword123",
            account_name=f"moved{suffix}",
        ),
    )
    project = Project(
        name="paper",
        title="Paper",
        git_repo_url=f"https://github.com/moved{suffix}/paper",
        owner_account_id=owner.account.id,
        is_public=True,
        path="old",
    )
    db.add(project)
    db.commit()
    project_id = project.id
    # It's found where it is now before anything reads its folder, and others
    # that moved, maybe another account's, are read again
    label, sync = app.warm._steps()[0]
    assert label == "repo-projects"
    queued: list[tuple[str, str, bool]] = []
    monkeypatch.setattr(app.git, "get_repo", lambda **kwargs: object())
    with monkeypatch.context() as m:
        m.setattr(
            app.projects,
            "sync_repo_projects",
            lambda **kwargs: app.projects.RepoSync(
                added=["new"],
                skipped=[],
                lead_name=None,
                moved=[
                    (project.owner_account_name, "paper"),
                    (project.owner_account_name, "paper~figs"),
                    ("other", "paper"),
                ],
            ),
        )
        m.setattr(
            app.tasks,
            "enqueue_warm",
            lambda owner, name, force=False: queued.append(
                (owner, name, force)
            ),
        )
        sync(project, None, db)
    name = f"moved{suffix}"
    assert queued == [
        (name, "new", False),
        (name, "paper~figs", True),
        ("other", "paper", True),
    ]
    read: list[str | None] = []
    move_to = "new"

    def move(project: Project, user: object, session: Session) -> None:
        project.path = move_to
        session.add(project)
        session.commit()

    def fail(project: Project, user: object, session: Session) -> None:
        session.execute(sqlalchemy.text("select nothing"))

    def record(project: Project, user: object, session: Session) -> None:
        read.append(session.get_one(Project, project.id).path)

    steps = [("repo-projects", move), ("read", record)]
    monkeypatch.setattr(app.warm, "_steps", lambda: steps)
    monkeypatch.setattr(
        app.git, "resolve_commit_sha", lambda repo, ref: "a" * 40
    )
    monkeypatch.setattr(
        app.projects, "_resolve_github_collaborator_access", lambda **kw: None
    )
    assert app.warm.warm_project(name, "paper")["failed"] == []
    assert read == ["new"]
    assert "already_warm_at" in app.warm.warm_project(name, "paper")
    # Moved by another project's warm, at the same commit
    db.expire_all()
    db.get_one(Project, project_id).path = move_to = "newer"
    db.commit()
    assert app.warm.warm_project(name, "paper")["failed"] == []
    assert read == ["new", "newer"]
    # A step that fails in the database doesn't stop the rest
    steps.insert(1, ("fail", fail))
    result = app.warm.warm_project(name, "paper", force=True)
    assert result["failed"] == ["fail"] and len(read) == 3
    db.expire_all()
    db.delete(db.get_one(Project, project_id))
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
