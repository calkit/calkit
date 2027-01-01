"""Tests for app.projects."""

import base64
import posixpath
import uuid
from collections.abc import Generator
from datetime import timedelta
from pathlib import Path
from typing import Any

import git
import pytest
from fastapi import HTTPException
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

import app.dvc
import app.github
import app.projects
import app.storage
import app.users
from app.config import settings
from app.core import utcnow
from app.models import (
    ROLE_IDS,
    Account,
    Project,
    StorageResource,
    User,
    UserCreate,
    UserProjectAccess,
)
from app.storage import ProjectStorage
from app.tests import create_random_user


def _make_project() -> Project:
    account = Account(
        id=uuid.uuid4(),
        name="owneracct",
        github_name="ownergh",
        user_id=uuid.uuid4(),
    )
    return Project(
        id=uuid.uuid4(),
        name="project-name",
        title="Project Name",
        git_repo_url=f"https://github.com/ownergh/project-name-{uuid.uuid4().hex[:8]}",
        owner_account_id=account.id,
        owner_account=account,
    )


def test_normalize_git_repo_urls_migration(db: Session) -> None:
    import importlib.util

    from alembic.operations import Operations
    from alembic.runtime.migration import MigrationContext

    from app import users
    from app.models import UserCreate

    suffix = uuid.uuid4().hex[:8]
    owner = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"urls-{suffix}@example.com",
            password="testpassword123",
            account_name=f"urls{suffix}",
        ),
    )
    base = f"https://github.com/Owner{suffix}"
    ssh = f"git@github.com:Owner{suffix}"
    www = f"https://www.github.com/Owner{suffix}"
    # Each as the URL saved, folder, and URL expected
    cases = [
        (f"{base}/plain", None, f"{base}/plain"),
        (f"{base}/My.Repo.git", None, f"{base}/My.Repo"),
        (f"{base}/slash/", None, f"{base}/slash"),
        (f"http://github.com/Owner{suffix}/http", None, f"{base}/http"),
        (f"{www}/www", None, f"{base}/www"),
        (f"{ssh}/scp.git", None, f"{base}/scp"),
        (f"ssh://{ssh.replace(':', '/')}/ssh", None, f"{base}/ssh"),
        (f"https://u:t@github.com/Owner{suffix}/auth", None, f"{base}/auth"),
        (f"https://gitlab.com/o{suffix}/p.git", None, None),
        # Another folder of a repo isn't a duplicate, but the same one is,
        # whatever its case, and is left for someone to sort out
        (f"{www}/plain", "sub", f"{base}/plain"),
        (f"{base}/dup", None, f"{base}/dup"),
        (f"{www}/DUP", None, None),
    ]
    expected = {}
    for n, (url, path, want) in enumerate(cases):
        project = Project(
            name=f"url-{suffix}-{n}",
            title="URL form",
            git_repo_url=url,
            path=path,
            owner_account_id=owner.account.id,
        )
        db.add(project)
        db.flush()
        expected[project.id] = want or url
    # A submodule's project can be of the same repo as another
    nested = Project(
        subproject_name="nested",
        title="Nested",
        git_repo_url=f"{www}/plain",
        superproject_id=next(iter(expected)),
        owner_account_id=owner.account.id,
    )
    db.add(nested)
    db.commit()
    expected[nested.id] = f"{base}/plain"
    fpath = (
        Path(__file__).resolve().parents[1]
        / "alembic"
        / "versions"
        / "c1d7a4e80b36_normalize_project_git_repo_urls.py"
    )
    spec = importlib.util.spec_from_file_location("urls_migration", fpath)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    with Operations.context(MigrationContext.configure(db.connection())):
        migration.upgrade()
    db.commit()
    db.expire_all()
    saved = db.exec(
        select(Project.id, Project.git_repo_url).where(
            Project.owner_account_id == owner.account.id
        )
    ).all()
    assert {id_: url for id_, url in saved} == expected


def _init_repo(repo_dir: Path) -> tuple[git.Repo, str]:
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    notes = repo_dir / "notes.txt"
    notes.write_text("version-one\n")
    repo.git.add(["notes.txt"])
    repo.git.commit(["-m", "Add v1 notes"])
    ref_v1 = repo.head.commit.hexsha
    notes.write_text("version-two\n")
    (repo_dir / "new-file.txt").write_text("new\n")
    repo.git.add(["notes.txt", "new-file.txt"])
    repo.git.commit(["-m", "Update notes and add new file"])
    return repo, ref_v1


def test_get_project_case_insensitive(db: Session) -> None:
    account = Account(
        id=uuid.uuid4(),
        name="casetest-owner",
        github_name="CaseTest-Owner",
    )
    project = Project(
        id=uuid.uuid4(),
        name="my-project",
        title="My Project",
        git_repo_url=f"https://github.com/CaseTest-Owner/my-project-{uuid.uuid4().hex[:8]}",
        owner_account_id=account.id,
        owner_account=account,
    )
    db.add(account)
    db.add(project)
    db.commit()
    # Exact match works
    found = app.projects.get_project(
        session=db, owner_name="casetest-owner", project_name="my-project"
    )
    assert found.id == project.id
    # Mixed-case owner and project name both resolve correctly
    found_mixed = app.projects.get_project(
        session=db, owner_name="CASETEST-OWNER", project_name="My-Project"
    )
    assert found_mixed.id == project.id
    # Clean up
    db.delete(project)
    db.delete(account)
    db.commit()


def test_subprojects_are_told_apart_from_repo_neighbors(db: Session) -> None:
    for given, expected in [
        (None, None),
        ("", None),
        (".", None),
        ("examples/demo/", "examples/demo"),
        ("./examples//demo", "examples/demo"),
        ("examples\\demo", "examples/demo"),
    ]:
        assert app.projects.normalize_project_path(given) == expected
    for bad in ["/examples", "../elsewhere", "examples/../../x", ".git/x"]:
        with pytest.raises(ValueError):
            app.projects.normalize_project_path(bad)
    suffix = uuid.uuid4().hex[:8]
    account = Account(
        id=uuid.uuid4(), name=f"mono{suffix}", github_name=f"mono{suffix}"
    )
    url = f"https://github.com/mono{suffix}/repo"
    root, paper, figs, example = [
        Project(
            id=uuid.uuid4(),
            name=name,
            title=name,
            git_repo_url=url + (".git" if name == "figs" else ""),
            path=path,
            owner_account_id=account.id,
            owner_account=account,
        )
        for name, path in [
            ("root", None),
            ("paper", "paper"),
            ("figs", "paper/figs"),
            ("example", "examples/demo"),
        ]
    ]
    db.add(account)
    db.add_all([root, paper, figs, example])
    db.commit()
    # Listed relative to the superproject's own folder, and only listed ones
    # are nested, keeping their rows: the example shares the repo but isn't
    # part of the root
    app.projects.link_subprojects(
        session=db, project=root, ck_info={"subprojects": [{"path": "paper"}]}
    )
    app.projects.link_subprojects(
        session=db, project=paper, ck_info={"subprojects": ["figs"]}
    )
    db.refresh(paper)
    db.refresh(figs)
    db.refresh(example)
    assert paper.superproject_id == root.id
    assert figs.superproject_id == paper.id
    assert example.superproject_id is None
    assert (paper.name, paper.subproject_name) == (None, "paper")
    assert (figs.address, example.address) == ("root~paper~figs", "example")
    assert figs.root.id == root.id
    # Found by address, which the owner's top-level names can't shadow
    for address, expected in [
        ("root~paper~figs", figs),
        ("ROOT~Paper", paper),
        ("paper", None),
        ("root~figs", None),
    ]:
        found = app.projects.find_project(db, account.name, address)
        assert (found.id if found else None) == (
            expected.id if expected else None
        )
    # A name a sibling uses isn't nested again
    other = Project(
        id=uuid.uuid4(),
        name="figs",
        title="figs",
        git_repo_url=url,
        path="paper/other",
        owner_account_id=account.id,
        owner_account=account,
    )
    db.add(other)
    db.commit()
    assert app.projects.link_subprojects(
        session=db, project=paper, ck_info={"subprojects": ["other"]}
    ) == ["paper/other: 'figs' is already a subproject of 'root~paper'"]
    assert {p.id for p in app.projects.get_repo_projects(db, url)} == {
        root.id,
        paper.id,
        figs.id,
        example.id,
        other.id,
    }
    for project in [figs, paper, root, example]:
        db.delete(project)
    db.delete(account)
    db.commit()


def test_sync_repo_projects(
    tmp_path: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import settings

    suffix = uuid.uuid4().hex[:8]
    account = Account(
        id=uuid.uuid4(), name=f"sync{suffix}", github_name=f"sync{suffix}"
    )
    url = f"https://github.com/sync{suffix}/repo"

    def make_project(name: str, **kwargs) -> Project:
        return Project(
            id=uuid.uuid4(),
            name=f"{name}-{suffix}",
            owner_account_id=account.id,
            owner_account=account,
            **({"git_repo_url": url, "title": name} | kwargs),
        )

    root = make_project("root", title="Old title", is_public=True)
    # A name the owner already uses, for a project in another repo
    elsewhere = make_project(
        "taken", git_repo_url=f"https://github.com/sync{suffix}/other"
    )
    # A listed folder that was made a project of its own before subprojects
    # were kept off the hub, and a submodule's repo that's its own project
    kept = make_project("kept", path="kept")
    code = make_project(
        "code", git_repo_url=f"https://github.com/Sync{suffix}/Code"
    )
    # Someone else's project, which listing it as a submodule doesn't claim
    stranger = Account(
        id=uuid.uuid4(), name=f"other{suffix}", github_name=f"other{suffix}"
    )
    lib = Project(
        id=uuid.uuid4(),
        name=f"lib-{suffix}",
        title="Lib",
        git_repo_url=f"https://github.com/other{suffix}/lib",
        owner_account_id=stranger.id,
        owner_account=stranger,
    )
    db.add_all([account, stranger])
    db.add_all([root, elsewhere, kept, code, lib])
    db.commit()
    this_hub = settings.frontend_host.split("://", 1)[-1]
    files = {
        "calkit.yaml": (
            f"name: root-{suffix}\ntitle: New title\n"
            "description: From calkit.yaml\nsubprojects:\n"
            "  - path: paper\n  - path: kept\n"
            "  - path: code\n    description: The model\n"
            "  - path: lib\n  - path: ../outside\n  - path: vendor/Solver\n"
        ),
        # A subproject is nested under its superproject rather than a
        # project of its own, whatever its hub says, and so is one of its own
        "paper/calkit.yaml": (
            f"name: paper-{suffix}\ntitle: The paper\n"
            f"hub: {settings.frontend_host}\nsubprojects:\n  - figs\n"
            "  - long\n"
        ),
        "paper/figs/calkit.yaml": "title: Figures\n",
        "paper/long/calkit.yaml": "name: Not a name!\n",
        # Read whatever characters its folder's name has
        "exämple/calkit.yaml": f"name: umlaut-{suffix}\nhub: {this_hub}\n",
        "kept/calkit.yaml": f"name: kept-{suffix}\ntitle: Kept\n",
        # A neighbor on the same hub, written without a scheme
        "examples/demo/calkit.yaml": (
            f"name: Demo-{suffix}\nhub: {this_hub}/\n"
        ),
        "other-hub/calkit.yaml": (
            f"name: other-{suffix}\nhub: https://hub.example.org\n"
        ),
        "no-name/calkit.yaml": "title: A folder with no project name\n",
        "taken/calkit.yaml": f"name: taken-{suffix}\nhub: {this_hub}\n",
        # Without a hub, e.g., a copied example or a test fixture
        "fixture/calkit.yaml": f"name: fixture-{suffix}\n",
        "not-a-mapping/calkit.yaml": "- a list\n",
        ".gitmodules": (
            '[submodule "code"]\n\tpath = code\n'
            f"\turl = git@github.com:sync{suffix}/code.git\n"
            '[submodule "lib"]\n\tpath = lib\n'
            f"\turl = https://github.com/other{suffix}/lib\n"
            '[submodule "solver"]\n\tpath = vendor/Solver\n'
            f"\turl = https://github.com/Other{suffix}/Solver.git\n"
        ),
    }
    repo = git.Repo.init(tmp_path / "repo")
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    for fpath, text in files.items():
        (tmp_path / "repo" / fpath).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "repo" / fpath).write_text(text)
    repo.git.add(["-A"])
    for gitlink in ["code", "lib", "vendor/Solver"]:
        repo.git.update_index(
            "--add", "--cacheinfo", f"160000,{'a' * 40},{gitlink}"
        )
    repo.git.commit(["-m", "Add projects"])
    # Whether GitHub says a submodule's repo is public
    repo_public = {"value": True}
    monkeypatch.setattr(
        app.github, "repo_is_public", lambda repo: repo_public["value"]
    )
    result = app.projects.sync_repo_projects(
        session=db, project=root, repo=repo
    )
    # The neighbor is added as a project, and the subprojects nested, each
    # going by its superprojects' names and its own, including a submodule
    # whose repo isn't a project of its own
    paper_name = f"root-{suffix}~paper-{suffix}"
    assert result.added == [
        f"demo-{suffix}",
        f"umlaut-{suffix}",
        paper_name,
        f"root-{suffix}~solver",
        f"{paper_name}~figs",
    ]
    assert len(result.skipped) == 2
    assert "taken" in result.skipped[0] and "already used" in result.skipped[0]
    assert "paper/long" in result.skipped[1]
    assert "isn't a valid name" in result.skipped[1]
    assert result.lead_name is None
    db.expire_all()
    by_path = {p.path: p for p in app.projects.get_repo_projects(db, url)}
    assert set(by_path) == {
        None,
        "kept",
        "examples/demo",
        "exämple",
        "paper",
        "paper/figs",
    }
    # A repo is public or private as a whole, so they all follow the root
    assert all(p.is_public for p in by_path.values())
    paper = by_path["paper"]
    assert (paper.name, paper.subproject_name, paper.address) == (
        None,
        f"paper-{suffix}",
        paper_name,
    )
    assert (paper.title, paper.superproject_id) == ("The paper", root.id)
    assert paper.owner_account_id == account.id and paper.is_public
    figs = by_path["paper/figs"]
    assert (figs.address, figs.title, figs.superproject_id) == (
        f"{paper_name}~figs",
        "Figures",
        paper.id,
    )
    # Nested ones aren't listed as the owner's projects
    assert {
        p.name
        for p in db.exec(
            select(Project).where(
                Project.owner_account_id == account.id,
                app.projects.top_level_clause(),
            )
        ).all()
    } == {
        root.name,
        elsewhere.name,
        code.name,
        f"demo-{suffix}",
        f"umlaut-{suffix}",
    }
    assert by_path[None].title == "New title"
    assert by_path[None].description == "From calkit.yaml"
    demo = by_path["examples/demo"]
    assert demo.is_public is True
    assert demo.owner_account_id == account.id
    # Without a title of its own, a project is titled by its name
    assert demo.title == f"demo-{suffix}"
    assert demo.superproject_id is None
    # The listed project of its own is nested, keeping its row and its name
    kept = by_path["kept"]
    assert (kept.superproject_id, kept.name, kept.address) == (
        root.id,
        None,
        f"root-{suffix}~kept-{suffix}",
    )
    # A submodule whose repo is a project of its own keeps its own access,
    # so it isn't nested but found when its superproject is shown
    db.refresh(code)
    db.refresh(lib)
    assert code.superproject_id is None and lib.superproject_id is None
    assert app.projects.get_submodule_subprojects(
        db,
        root,
        app.projects.get_ck_info_from_repo(repo, read_only=True),
        app.projects.get_submodule_urls(repo, repo.head.commit.hexsha),
    ) == [("code", code), ("lib", lib)]
    # One whose repo isn't is nested, read from its own repo, and isn't one
    # of that repo's projects, which aren't its superproject's to change
    solver_url = f"https://github.com/other{suffix}/solver"
    assert app.projects.get_repo_projects(db, solver_url) == []
    solver = db.exec(
        select(Project).where(Project.git_repo_url == solver_url)
    ).one()
    assert (
        solver.superproject_id,
        solver.subproject_name,
        solver.path,
        solver.title,
        solver.is_public,
    ) == (root.id, "solver", None, "Solver", True)
    # Its visibility follows its repo's on each push, unless GitHub can't say
    for value, expected in [(None, True), (False, False), (True, True)]:
        repo_public["value"] = value
        app.projects.sync_repo_projects(session=db, project=root, repo=repo)
        db.refresh(solver)
        assert solver.is_public is expected
    # Its own repo's warm takes its title, but adds none of its folders as
    # its superproject's owner's projects
    solver_repo = git.Repo.init(tmp_path / "solver")
    solver_repo.git.config(["user.name", "CI Test"])
    solver_repo.git.config(["user.email", "ci-test@example.com"])
    (tmp_path / "solver" / "calkit.yaml").write_text(
        "name: solver\ntitle: The solver\n"
    )
    (tmp_path / "solver" / "demo").mkdir()
    (tmp_path / "solver" / "demo" / "calkit.yaml").write_text(
        f"name: solver-demo-{suffix}\nhub: {this_hub}\n"
    )
    solver_repo.git.add(["-A"])
    solver_repo.git.commit(["-m", "Add solver"])
    result = app.projects.sync_repo_projects(
        session=db, project=solver, repo=solver_repo
    )
    assert result.added == []
    assert app.projects.get_repo_projects(db, solver_url) == []
    db.refresh(solver)
    assert (solver.title, solver.superproject_id) == ("The solver", root.id)
    # Only the lead adds projects, and a name is reported, not applied
    (tmp_path / "repo" / "later").mkdir()
    (tmp_path / "repo" / "later" / "calkit.yaml").write_text(
        f"name: later-{suffix}\nhub: {this_hub}\n"
    )
    (tmp_path / "repo" / "examples" / "demo" / "calkit.yaml").write_text(
        f"name: renamed-{suffix}\ntitle: The demo, revised\nhub: {this_hub}\n"
    )
    (tmp_path / "repo" / "calkit.yaml").write_text(
        f"name: root-{suffix}\ntitle: New title\nsubprojects:\n"
        "  - path: paper\n"
    )
    (tmp_path / "repo" / "kept" / "calkit.yaml").write_text(
        f"name: kept-{suffix}\ntitle: Kept\nhub: {this_hub}\n"
    )
    (tmp_path / "repo" / "paper" / "calkit.yaml").write_text(
        f"name: paper-{suffix}\ntitle: The paper\n"
    )
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Add another"])
    result = app.projects.sync_repo_projects(
        session=db, project=demo, repo=repo
    )
    assert result.added == []
    assert (result.lead_owner, result.lead_name) == (account.name, root.name)
    assert len(result.skipped) == 1
    assert f"renamed-{suffix}" in result.skipped[0]
    db.refresh(demo)
    assert demo.title == "The demo, revised"
    assert demo.name == f"demo-{suffix}"
    result = app.projects.sync_repo_projects(
        session=db, project=root, repo=repo
    )
    # Dropped from the list, one whose folder would be added as a project
    # becomes one, and the others stay nested rather than lose their data
    assert result.added == [f"later-{suffix}", f"kept-{suffix}"]
    assert any(
        r.startswith("paper/figs: no longer listed") for r in result.skipped
    )
    assert any(
        r.startswith(f"{solver_url}: no longer listed") for r in result.skipped
    )
    db.expire_all()
    kept = db.get(Project, kept.id)
    assert (kept.superproject_id, kept.name, kept.subproject_name) == (
        None,
        f"kept-{suffix}",
        None,
    )
    assert db.get(Project, figs.id).superproject_id == paper.id
    assert db.get(Project, paper.id).superproject_id == root.id
    # Deleting a project deletes its subprojects
    for project in [
        p
        for p in app.projects.get_repo_projects(db, url)
        if p.superproject_id is None
    ] + [elsewhere, db.get(Project, code.id), db.get(Project, lib.id)]:
        db.delete(project)
        db.commit()
    db.expire_all()
    assert app.projects.get_repo_projects(db, url) == []
    db.delete(account)
    db.delete(stranger)
    db.commit()


class _MovingRepo:
    """A repo on the hub whose projects are moved around in it."""

    def __init__(self, tmp_path: Path, db: Session) -> None:
        self.db = db
        self.suffix = uuid.uuid4().hex[:8]
        self.hub = settings.frontend_host
        name = f"move{self.suffix}"
        self.account = Account(id=uuid.uuid4(), name=name, github_name=name)
        self.url = f"https://github.com/{name}/repo"
        self.root = Project(
            id=uuid.uuid4(),
            name="root",
            title="Root",
            git_repo_url=self.url,
            owner_account_id=self.account.id,
            owner_account=self.account,
        )
        db.add_all([self.account, self.root])
        db.commit()
        self.dir = tmp_path / "repo"
        self.git_repo = git.Repo.init(self.dir)
        self.git = self.git_repo.git
        self.git.config(["user.name", "CI Test"])
        self.git.config(["user.email", "ci-test@example.com"])

    def write(self, files: dict[str, str]) -> None:
        for path, text in files.items():
            (self.dir / path).parent.mkdir(parents=True, exist_ok=True)
            (self.dir / path).write_text(text)

    def make(self, folder: str, name: str = "", *subs: str) -> None:
        """Write a project with files only it has."""
        key = folder.replace("/", "-")
        self.write(
            {
                f"{folder}/{n}.py": f"print('{key} {n}')\n"
                for n in ("fit", "plot", "run")
            }
        )
        self.name(folder, name, *subs)

    def name(self, folder: str, name: str = "", *subs: str) -> None:
        """Write a project's calkit.yaml, with its name and subprojects."""
        self.write(
            {
                posixpath.join(folder, "calkit.yaml"): (
                    f"name: {name}\n" if name else ""
                )
                + "title: Some project\nkind: study\n"
                + ("subprojects:\n" if subs else "")
                + "".join(f"  - path: {p}\n" for p in subs)
            }
        )

    def set_subprojects(self, *subs: str) -> None:
        self.name("", "root", *subs)

    def move(self, old: str, new: str) -> None:
        (self.dir / new).parent.mkdir(parents=True, exist_ok=True)
        self.git.mv(old, new)

    def commit(self) -> str:
        self.git.add(["-A"])
        self.git.commit(["-m", "Change", "--allow-empty"])
        return self.git_repo.head.commit.hexsha

    def sync(self) -> app.projects.RepoSync:
        result = app.projects.sync_repo_projects(
            session=self.db, project=self.root, repo=self.git_repo
        )
        self.db.expire_all()
        return result

    def push(self) -> app.projects.RepoSync:
        self.commit()
        return self.sync()

    def find(self, address: str, former: bool = True) -> Project | None:
        return app.projects.find_project(
            self.db, self.account.name, address, former=former
        )

    @property
    def rows(self) -> dict[str | None, tuple[uuid.UUID, str]]:
        """Each project's ID and address, by folder."""
        return {
            p.path: (p.id, p.address)
            for p in app.projects.get_repo_projects(self.db, self.url)
        }

    def delete(self) -> None:
        self.db.rollback()
        for project in app.projects.get_repo_projects(self.db, self.url):
            self.db.delete(project)
        self.db.commit()
        self.db.delete(self.account)
        self.db.commit()


@pytest.fixture
def moving(tmp_path: Path, db: Session) -> Generator[_MovingRepo, None, None]:
    repo = _MovingRepo(tmp_path, db)
    yield repo
    repo.delete()


def test_sync_repo_projects_follows_moved_folders(moving: _MovingRepo) -> None:
    one = f"one-{moving.suffix}"
    moving.set_subprojects("pilot", "study")
    moving.make("pilot", "pilot")
    moving.make("study", "study", "figs")
    moving.make("study/figs")
    moving.write(
        {"demos/one/calkit.yaml": f"name: {one}\nhub: {moving.hub}\n"}
    )
    moving.push()
    first_sha = moving.git_repo.head.commit.hexsha
    before = {path: row[0] for path, row in moving.rows.items()}
    assert set(before) == {None, "pilot", "study", "study/figs", "demos/one"}
    # Two subprojects renamed in one push, one with another in it and one in
    # a deeper folder, and a project of its own, whose files all changed
    moving.move("pilot", "experiments/first")
    moving.move("study", "analysis")
    moving.move("demos/one", "examples/one")
    moving.set_subprojects("experiments/first", "analysis")
    moving.name("experiments/first", "first")
    moving.name("analysis", "analysis", "figs")
    moving.write(
        {
            "examples/one/calkit.yaml": (
                f"title: Rewritten\nhub: {moving.hub}\nname: {one}\n"
            )
        }
    )
    result = moving.push()
    assert result.added == [] and result.skipped == []
    owner = moving.account.name
    assert set(result.moved) == {
        (owner, one),
        (owner, "root~first"),
        (owner, "root~analysis"),
        (owner, "root~analysis~figs"),
    }
    assert moving.rows == {
        None: (before[None], "root"),
        "experiments/first": (before["pilot"], "root~first"),
        "analysis": (before["study"], "root~analysis"),
        "analysis/figs": (before["study/figs"], "root~analysis~figs"),
        "examples/one": (before["demos/one"], one),
    }
    # Links to where they were still lead to them, other than to delete them
    for old in ("pilot", "study", "study/figs"):
        address = "root~" + old.replace("/", "~")
        project = moving.find(address)
        assert project is not None and project.id == before[old]
        assert moving.find(address, former=False) is None
    # Nothing changes when it's pushed again
    result = moving.push()
    assert result.added == [] and result.moved == []
    # A new project with an old name has its address
    moving.set_subprojects("experiments/first", "analysis", "pilot")
    moving.make("pilot", "pilot")
    assert moving.push().added == ["root~pilot"]
    assert moving.find("root~pilot").path == "pilot"
    # Moved twice in one push, and by a merge, on a branch that moved it twice
    moving.move("experiments/first", "tmp")
    moving.set_subprojects("tmp", "analysis", "pilot")
    moving.name("tmp", "tmp")
    moving.commit()
    moving.move("tmp", "second")
    moving.set_subprojects("second", "analysis", "pilot")
    moving.name("second", "second")
    moving.commit()
    default = moving.git_repo.active_branch.name
    moving.git.checkout(["-b", "move"])
    for name in ("draft", "final"):
        moving.move("analysis" if name == "draft" else "draft", name)
        moving.set_subprojects("second", name, "pilot")
        moving.name(name, name, "figs")
        moving.commit()
    moving.git.checkout([default])
    moving.write({"analysis/fit.py": "print('changed')\n"})
    moving.commit()
    moving.git.merge(["move", "--no-edit"])
    moving.sync()
    assert moving.rows["second"] == (before["pilot"], "root~second")
    assert moving.rows["final"] == (before["study"], "root~final")
    assert moving.rows["final/figs"] == (
        before["study/figs"],
        "root~final~figs",
    )
    # Through all of its old names
    assert moving.find("root~study~figs").id == before["study/figs"]
    # A superproject and what's in it moved apart, and renamed, in one push
    moving.move("final", "paper")
    moving.move("paper/figs", "paper/plots")
    moving.set_subprojects("second", "paper", "pilot")
    moving.name("paper", "paper", "plots")
    moving.push()
    assert moving.rows["paper"] == (before["study"], "root~paper")
    assert moving.rows["paper/plots"] == (
        before["study/figs"],
        "root~paper~plots",
    )
    # Renamed without being moved, including to another's old name, unless
    # the name's taken
    moving.name("second", "pilot")
    moving.name("pilot", "third")
    moving.name("paper/plots", "charts")
    moving.push()
    assert moving.rows["second"] == (before["pilot"], "root~pilot")
    assert moving.rows["pilot"][1] == "root~third"
    assert moving.rows["paper/plots"][1] == "root~paper~charts"
    moving.name("pilot", "paper")
    result = moving.push()
    assert result.moved == [] and moving.rows["pilot"][1] == "root~third"
    assert any("'paper' is already in" in x for x in result.skipped)
    # Too long a path for the hub doesn't stop the rest
    long_path = "/".join(["a" * 200] * 3)
    moving.move("second", long_path)
    moving.set_subprojects(long_path, "paper", "pilot")
    moving.name("pilot", "fourth")
    result = moving.push()
    assert f"{long_path}: path is too long" in result.skipped
    assert moving.rows["pilot"][1] == "root~fourth"
    # Moved on a branch that's merged with its parents the other way around
    moving.make("side", "side")
    moving.set_subprojects("paper", "pilot", "side")
    moving.git.checkout(["-b", "local", "HEAD"])
    moving.git.checkout([default])
    moving.push()
    side_id = moving.rows["side"][0]
    side_sha = moving.git_repo.head.commit.hexsha
    moving.move("side", "aside")
    moving.set_subprojects("paper", "pilot", "aside")
    moving.name("aside", "aside")
    moving.commit()
    moving.git.checkout(["local"])
    moving.git.commit(["--allow-empty", "-m", "Local"])
    moving.git.merge(["--no-edit", default])
    moving.git.checkout([default])
    moving.git.merge(["--ff-only", "local"])
    moving.sync()
    assert moving.rows["aside"] == (side_id, "root~aside")
    assert (
        app.git.get_path_at_ref(
            moving.find("root~aside"), moving.git_repo, side_sha
        )
        == "side"
    )
    # Taken back by a force push
    moving.git.reset(["--hard", first_sha])
    moving.sync()
    assert moving.rows["study"] == (before["study"], "root~study")
    assert moving.rows["study/figs"][0] == before["study/figs"]
    assert moving.rows["demos/one"][0] == before["demos/one"]


def test_sync_repo_projects_tells_moved_projects_apart(
    moving: _MovingRepo,
) -> None:
    template = {f"lib{n}.py": f"print({n})\n" for n in range(5)}

    def make(folder: str, name: str = "") -> None:
        # Alike but for one file
        moving.make(folder, name or folder)
        for n in ("fit", "plot", "run"):
            (moving.dir / folder / f"{n}.py").unlink()
        moving.write({f"{folder}/{p}": text for p, text in template.items()})
        moving.write({f"{folder}/data.csv": f"{folder}\n"})

    # Something new from the same template, in the push that took an old one
    # away or a later one, isn't the old one
    moving.set_subprojects("made1", "made2", "made3")
    for folder in ("made1", "made2", "made3"):
        make(folder)
    moving.push()
    before = {path: row[0] for path, row in moving.rows.items()}
    moving.git.rm(["-r", "made1", "made2"])
    moving.set_subprojects("made3", "made4")
    make("made4")
    result = moving.push()
    assert result.moved == [] and result.added == ["root~made4"]
    assert any("can't tell if it's" in x for x in result.skipped)
    moving.set_subprojects("made3", "made4", "made5")
    make("made5")
    assert moving.push().added == ["root~made5"]
    for folder in ("made1", "made2"):
        assert moving.rows[folder][0] == before[folder]
    # Two that are the same, moved and renamed at once, can't be told apart,
    # unless they keep their names
    subs = ["made3", "made4", "made5"]
    moving.set_subprojects(*subs, "twin1", "twin2", "twin3", "twin4")
    for n in range(1, 5):
        moving.name(f"twin{n}", f"twin{n}")
        moving.write({f"twin{n}/a.py": "print('a')\n"})
    moving.push()
    before = {path: row[0] for path, row in moving.rows.items()}
    for n in range(1, 5):
        moving.move(f"twin{n}", f"copy{n}")
    moving.name("copy1", "copy1")
    moving.name("copy2", "copy2")
    moving.set_subprojects(*subs, "copy1", "copy2", "copy3", "copy4")
    result = moving.push()
    assert result.added == ["root~copy1", "root~copy2"]
    for folder in ("twin1", "twin2"):
        assert moving.rows[folder][0] == before[folder]
    assert moving.rows["copy3"] == (before["twin3"], "root~twin3")
    assert moving.rows["copy4"] == (before["twin4"], "root~twin4")
    # One that's known to be somewhere unlisted isn't another with its name
    moving.set_subprojects(*subs, "copy1", "copy2", "copy3", "copy4", "same")
    moving.make("same")
    moving.push()
    same_id = moving.rows["same"][0]
    moving.move("same", "archive/same")
    moving.set_subprojects(
        *subs, "copy1", "copy2", "copy3", "copy4", "new/same"
    )
    moving.name("new/same", "same")
    moving.write({"new/same/a.txt": "new\n"})
    result = moving.push()
    assert result.moved == [] and moving.rows["same"][0] == same_id
    assert "new/same" not in moving.rows
    # One with nothing but a name isn't whatever was added with it
    subs += ["copy1", "copy2", "copy3", "copy4"]
    moving.set_subprojects(*subs, "bare")
    moving.write({"bare/calkit.yaml": "name: bare\n"})
    moving.push()
    moving.git.rm(["-r", "bare"])
    moving.set_subprojects(*subs, "other")
    moving.write({"other/calkit.yaml": "name: other\n", "other/a.txt": "a\n"})
    assert moving.push().added == ["root~other"]
    # Listed twice, e.g., after a merge, it's still one folder
    moving.move("other", "again")
    moving.set_subprojects(*subs, "again", "./again")
    moving.write({"again/a.txt": "a\n"})
    other_id = moving.find("root~other").id
    moving.push()
    assert moving.rows["again"][0] == other_id
    # Projects of their own stay where they are while their folder's there,
    # e.g., one the hub has under another name than its calkit.yaml, or whose
    # calkit.yaml can't be read, or that was copied
    hub_name = f"foo-{moving.suffix}"
    moving.write(
        {
            path: f"name: {name}-{moving.suffix}\nhub: {moving.hub}\n"
            for path, name in {
                "a/calkit.yaml": "foo",
                "exp1/calkit.yaml": "alpha",
                "exp2/calkit.yaml": "beta",
            }.items()
        }
    )
    moving.push()
    foo_id = moving.rows["a"][0]
    assert moving.rows["a"][1] == hub_name
    text = (moving.dir / "a/calkit.yaml").read_text()
    for changed in (text.replace("foo", "bar"), "<<<<<<<"):
        moving.write({"a/calkit.yaml": changed, "b/calkit.yaml": text})
        assert moving.push().moved == []
        assert moving.rows["a"] == (foo_id, hub_name)
    # Each moved to the folder the one before was in, over two pushes, with a
    # subproject one leaves behind
    ids = moving.rows
    for n, name in [(1, "alpha"), (2, "beta")]:
        moving.make(f"exp{n}/figs")
        moving.write(
            {
                f"exp{n}/calkit.yaml": (
                    f"name: {name}-{moving.suffix}\nhub: {moving.hub}\n"
                    "subprojects:\n  - path: figs\n"
                )
            }
        )
    moving.push()
    figs_ids = [moving.rows[f"exp{n}/figs"][0] for n in (1, 2)]
    moving.move("exp2", "exp3")
    moving.git.rm(["-r", "-f", "exp3/figs"])
    moving.push()
    moving.move("exp1", "exp2")
    moving.push()
    assert moving.rows["exp2"][0] == ids["exp1"][0]
    assert moving.rows["exp3"][0] == ids["exp2"][0]
    assert moving.rows["exp2/figs"] == (
        figs_ids[0],
        f"alpha-{moving.suffix}~figs",
    )
    assert moving.rows["exp3/figs"] == (
        figs_ids[1],
        f"beta-{moving.suffix}~figs",
    )


def test_get_path_at_ref(moving: _MovingRepo, tmp_path: Path) -> None:
    from app.git import get_path_at_ref

    def get_path(project_id: uuid.UUID, ref: str | None) -> str | None:
        project = moving.db.get_one(Project, project_id)
        return get_path_at_ref(project, moving.git_repo, ref)

    empty_sha = moving.commit()
    default = moving.git_repo.active_branch.name
    # Moved to the folder another was in before, with the name it had
    moving.set_subprojects("exp1", "exp2")
    moving.make("exp1")
    moving.make("exp2")
    moving.push()
    first_sha = moving.git_repo.head.commit.hexsha
    p_id, q_id = (moving.rows[f"exp{n}"][0] for n in (1, 2))
    moving.move("exp2", "exp3")
    moving.set_subprojects("exp1", "exp3")
    moving.push()
    second_sha = moving.git_repo.head.commit.hexsha
    # On a branch that's squashed, rather than merged
    moving.git.checkout(["-b", "squashed"])
    moving.move("exp1", "exp2")
    moving.set_subprojects("exp2", "exp3")
    moving.commit()
    moving.git.checkout([default])
    moving.git.merge(["--squash", "squashed"])
    moving.push()
    assert moving.rows["exp2"][0] == p_id and moving.rows["exp3"][0] == q_id
    for ref, p_path, q_path in [
        (None, "exp2", "exp3"),
        ("HEAD", "exp2", "exp3"),
        ("squashed", "exp2", "exp3"),
        (second_sha, "exp1", "exp3"),
        (first_sha, "exp1", "exp2"),
        # Before either was there, neither is where the other would be
        (empty_sha, "exp1", "exp2"),
    ]:
        assert (get_path(p_id, ref), get_path(q_id, ref)) == (p_path, q_path)
    assert app.projects.get_ck_info_for_ref(
        project=moving.db.get_one(Project, p_id),
        repo=moving.git_repo,
        ref=first_sha,
    ) == {"title": "Some project", "kind": "study"}
    # Another in its old folder on that branch, or its copy in the new one,
    # doesn't change which it is there
    moving.git.checkout(["squashed"])
    moving.make("exp1", "reused")
    moving.write({"exp1/fit.py": "print('reused')\n"})
    for name in ("plot", "run"):
        (moving.dir / f"exp1/{name}.py").unlink()
    reused_sha = moving.commit()
    assert get_path(p_id, reused_sha) == "exp2"
    moving.git.checkout(["-b", "copied", second_sha])
    moving.write(
        {
            f"exp2/{path.name}": path.read_text()
            for path in (moving.dir / "exp1").iterdir()
        }
    )
    assert get_path(p_id, moving.commit()) == "exp1"
    moving.git.checkout([default])
    # A commit that isn't there is left for whatever reads it
    assert get_path(p_id, "e" * 40) == "exp2"
    # Commits on a branch from before a move go in the folder it has there
    origin = git.Repo.init(tmp_path / "origin.git", bare=True)
    moving.git_repo.create_remote("origin", str(tmp_path / "origin.git"))
    commit_sha = app.git.commit_to_branch(
        project=moving.db.get_one(Project, p_id),
        repo=moving.git_repo,
        base=first_sha,
        files={"fit.py": "print('new')\n"},
        message="Edit",
        author=("CI Test", "ci-test@example.com"),
        branch="old",
    )
    changed = origin.git.diff(["--name-only", first_sha, commit_sha])
    assert changed == "exp1/fit.py"
    # History rewritten since, in a clone without the commit that moved it
    q = moving.db.get_one(Project, q_id)
    move_sha = q.former_locations[0].commit_sha
    q.former_locations[0].commit_sha = "f" * 40
    moving.db.commit()
    assert get_path(q_id, "HEAD") == "exp3"
    assert get_path(q_id, first_sha) == "exp2"
    q.former_locations[0].commit_sha = move_sha
    moving.db.commit()
    # Once it's gone, another in its old folder isn't it
    moving.git.rm(["-r", "exp2"])
    moving.name("exp1", "new")
    moving.write({"exp1/new.py": "print('new')\n"})
    moving.set_subprojects("exp1", "exp3")
    moving.push()
    assert moving.rows["exp1"][0] != p_id
    assert get_path(p_id, "HEAD") == "exp2"
    with pytest.raises(HTTPException):
        app.git.get_repo_tree_for_ref(
            moving.git_repo, "HEAD", path=get_path(p_id, "HEAD")
        )
    # Moves squashed with a new project in the old folder, and force pushed,
    # are found again, whichever files change after
    moving.make("exp5", "five")
    moving.set_subprojects("exp1", "exp3", "exp5")
    moving.push()
    before_sha = moving.git_repo.head.commit.hexsha
    five_id = moving.rows["exp5"][0]
    moving.move("exp5", "exp6")
    moving.set_subprojects("exp1", "exp3", "exp6")
    moving.push()
    moving.make("exp5", "other")
    moving.write({"exp5/fit.py": "print('other')\n"})
    moving.set_subprojects("exp1", "exp3", "exp5", "exp6")
    moving.push()
    moving.git.reset(["--soft", before_sha])
    moving.push()
    assert moving.rows["exp6"][0] == five_id
    assert get_path(five_id, "HEAD") == "exp6"
    moving.write({f"exp6/{n}.py": "new\n" for n in ("fit", "plot", "run")})
    moving.push()
    assert get_path(five_id, "HEAD") == "exp6"
    assert get_path(five_id, before_sha) == "exp5"


def test_subprojects_follow_their_superproject(
    db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    import fsspec
    from fastapi import HTTPException

    from app import users
    from app.models import ProjectDvcPush, UserCreate, UserProjectAccess
    from app.models.core import ROLE_IDS

    def make_user(name: str):
        return users.create_user(
            session=db,
            user_create=UserCreate(
                email=f"{name}@example.com",
                password="testpassword123",
                account_name=name,
                github_username=name,
            ),
        )

    suffix = uuid.uuid4().hex[:8]
    owner = make_user(f"sup{suffix}")
    collaborator = make_user(f"collab{suffix}")
    stranger = make_user(f"stranger{suffix}")
    url = f"https://github.com/sup{suffix}/repo"
    parent = Project(
        name="paper",
        title="Paper",
        git_repo_url=url,
        owner_account_id=owner.account.id,
    )
    db.add(parent)
    db.commit()
    nested = Project(
        subproject_name="figs",
        title="Figures",
        git_repo_url=url,
        path="figs",
        owner_account_id=owner.account.id,
        superproject_id=parent.id,
    )
    neighbor = Project(
        name=f"neighbor-{suffix}",
        title="Neighbor",
        git_repo_url=url,
        path="neighbor",
        owner_account_id=owner.account.id,
    )
    db.add_all([nested, neighbor])
    db.add(
        UserProjectAccess(
            project_id=parent.id,
            user_id=collaborator.id,
            role_id=ROLE_IDS["read"],
        )
    )
    db.commit()

    def get(user, level=None):
        return app.projects.get_project(
            session=db,
            owner_name=owner.account.name,
            project_name="paper~figs",
            current_user=user,
            min_access_level=level,
        )

    # A collaborator on a private superproject can open its subproject, as
    # far as they can open the superproject, and nobody else can
    assert get(collaborator, "read").current_user_access == "read"
    with pytest.raises(HTTPException) as e:
        get(collaborator, "write")
    assert e.value.status_code == 403
    assert get(owner, "write").current_user_access == "owner"
    with pytest.raises(HTTPException) as e:
        get(stranger, "read")
    assert e.value.status_code == 403
    # Its DVC objects are in its superproject's storage
    assert app.storage.get_storage_project(db, nested).id == parent.id
    assert app.storage.get_storage_project(db, neighbor).id == neighbor.id
    # A public superproject's folders are public, but a submodule nested in
    # it is a repo of its own, which its superproject's author can name
    # without being able to read, so beyond reading a public one, each user
    # gets only what GitHub gives them
    repo_public = {"value": False}
    monkeypatch.setattr(
        app.github, "repo_is_public", lambda repo: repo_public["value"]
    )
    on_github = {collaborator.id: "read", owner.id: "write"}

    def resolve(session, project, user):
        project.current_user_access = on_github.get(user.id)

    monkeypatch.setattr(
        app.projects, "_resolve_github_collaborator_access", resolve
    )
    parent.is_public = nested.is_public = True
    lib = Project(
        subproject_name="lib",
        title="Lib",
        git_repo_url=f"https://github.com/other{suffix}/lib",
        owner_account_id=owner.account.id,
        superproject_id=parent.id,
    )
    db.add_all([parent, nested, lib])
    db.commit()

    def can_read(user, address: str) -> bool:
        try:
            app.projects.get_project(
                session=db,
                owner_name=owner.account.name,
                project_name=address,
                current_user=user,
                min_access_level="read",
            )
        except HTTPException:
            return False
        return True

    readers = [None, stranger, collaborator]
    assert [can_read(u, "paper~figs") for u in readers] == [True, True, True]
    assert [can_read(u, "paper~lib") for u in readers] == [False, False, True]
    repo_public["value"] = True
    assert [can_read(u, "paper~lib") for u in readers] == [True, True, True]
    # And no more than that, even for its superproject's owner
    assert get(owner).current_user_access == "owner"
    assert (
        app.projects.get_project(
            session=db,
            owner_name=owner.account.name,
            project_name="paper~lib",
            current_user=owner,
        ).current_user_access
        == "write"
    )
    # A project with DVC objects stored under its own name isn't nested,
    # which would leave them behind, nor is a subproject with objects pushed
    # to it made top-level
    store = ProjectStorage(
        backend="s3", fs=fsspec.filesystem("memory"), data_prefix="/subdata"
    )
    monkeypatch.setattr(
        app.projects, "get_project_storage_locations", lambda s, p: [store]
    )
    assert not app.projects.has_stored_objects(db, neighbor)
    store.fs.pipe(
        store.make_project_path(
            owner.account.name, neighbor.name, "files/md5/ab/cd"
        ),
        b"x",
    )
    assert app.projects.has_stored_objects(db, neighbor)
    not_nested = app.projects.link_subprojects(
        db, parent, {"subprojects": ["neighbor"]}
    )
    assert len(not_nested) == 1 and "DVC objects" in not_nested[0]
    db.refresh(neighbor)
    assert neighbor.superproject_id is None
    assert not app.projects.has_stored_objects(db, nested)
    db.add(ProjectDvcPush(project_id=nested.id, user_id=owner.id))
    db.commit()
    assert app.projects.has_stored_objects(db, nested)
    # The database refuses a nested row with a name of its own, which would
    # be found by owner and name as if it were top-level
    neighbor.superproject_id = parent.id
    db.add(neighbor)
    with pytest.raises(IntegrityError):
        db.commit()
    db.rollback()
    for push in db.exec(
        select(ProjectDvcPush).where(ProjectDvcPush.project_id == nested.id)
    ).all():
        db.delete(push)
    for project in [nested, neighbor, lib, parent]:
        db.delete(project)
        db.commit()


def test_get_project_with_caps_in_account_name(db: Session) -> None:
    from app import users
    from app.models import UserCreate

    suffix = uuid.uuid4().hex[:8]
    account_name = f"CapsUser-{suffix}"
    caps_user = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"{account_name}@example.com",
            password="CapsPassword123",
            account_name=account_name,
            github_username=account_name,
        ),
    )
    project = Project(
        name="caps-project",
        title="Caps Project",
        git_repo_url=f"https://github.com/{account_name}/caps-project",
        owner_account_id=caps_user.account.id,
    )
    db.add(project)
    db.commit()
    try:
        # The stored name is lowercased; display_name preserves original casing.
        assert caps_user.account.name == account_name.lower()
        assert caps_user.account.display_name == account_name
        found = app.projects.get_project(
            session=db, owner_name=account_name, project_name="caps-project"
        )
        assert found.owner_account.display_name == account_name
        found_lower = app.projects.get_project(
            session=db,
            owner_name=account_name.lower(),
            project_name="caps-project",
        )
        assert found_lower.id == found.id
    finally:
        db.delete(project)
        db.delete(caps_user)
        db.commit()


def test_get_project_logged_in_without_min_access_level(db: Session) -> None:
    """A logged-in member can fetch a project with no min access level.

    Regression: the min_access_level check ran unconditionally for
    authenticated users, so the default ``min_access_level=None`` did
    ``access_levels[None]`` and raised KeyError. That broke release viewing for
    project members (the owner saw "release unavailable" for their own release).
    """
    from app import users
    from app.models import UserCreate

    suffix = uuid.uuid4().hex[:8]
    name = f"member-{suffix}"
    owner = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"{name}@example.com",
            password="MemberPassword123",
            account_name=name,
            github_username=name,
        ),
    )
    project = Project(
        name="member-view-project",
        title="Member View Project",
        git_repo_url=f"https://github.com/{name}/member-view-project",
        owner_account_id=owner.account.id,
    )
    db.add(project)
    db.commit()
    try:
        found = app.projects.get_project(
            session=db,
            owner_name=name,
            project_name="member-view-project",
            current_user=owner,
            min_access_level=None,
        )
        assert found.current_user_access == "owner"
    finally:
        db.delete(project)
        db.delete(owner)
        db.commit()


def test_get_project_not_signed_in(db: Session) -> None:
    suffix = uuid.uuid4().hex[:8]
    user = app.users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"public-{suffix}@example.com",
            password="testpassword123",
            account_name=f"public{suffix}",
        ),
    )
    project = Project(
        name="proj",
        title="Project",
        git_repo_url=f"https://github.com/public{suffix}/proj",
        owner_account_id=user.account.id,
        is_public=True,
    )
    db.add(project)
    db.commit()

    def get(level: Any) -> Project:
        return app.projects.get_project(
            session=db,
            owner_name=f"public{suffix}",
            project_name="proj",
            current_user=None,
            min_access_level=level,
        )

    # A public project can be read, but nothing more
    for level in (None, "read"):
        assert get(level).current_user_access == "read"
    for level in ("write", "admin", "owner"):
        with pytest.raises(HTTPException) as e:
            get(level)
        assert e.value.status_code == 403
    # And a private one can't
    project.is_public = False
    db.add(project)
    db.commit()
    assert get(None).current_user_access is None
    with pytest.raises(HTTPException) as e:
        get("read")
    assert e.value.status_code == 403


def test_get_project_org_owned(db: Session) -> None:
    from types import SimpleNamespace
    from unittest.mock import patch

    import requests
    from fastapi import HTTPException

    from app import users
    from app.models import (
        ROLE_IDS,
        Org,
        User,
        UserCreate,
        UserOrgMembership,
        UserProjectAccess,
    )

    suffix = uuid.uuid4().hex[:8]
    org = Org(
        account=Account(
            name=f"org{suffix}",
            display_name="Org",
            github_name=f"Org{suffix}",
        )
    )
    db.add(org)
    db.commit()
    db.refresh(org)
    project = Project(
        name=f"org-proj-{suffix}",
        title="Org Project",
        git_repo_url=f"https://github.com/Org{suffix}/org-proj-{suffix}",
        owner_account_id=org.account.id,
    )
    db.add(project)
    db.commit()
    github_permission = "write"
    github_status = 200
    github_text = ""

    def make_user(name: str):
        return users.create_user(
            session=db,
            user_create=UserCreate(
                email=f"{name}{suffix}@example.com",
                password="UserPassword123",
                account_name=f"{name}{suffix}",
                github_username=f"{name}{suffix}",
            ),
        )

    def access(user) -> str | None:
        with (
            patch("app.users.get_github_token", return_value="t"),
            patch(
                "app.projects.requests.get",
                return_value=SimpleNamespace(
                    status_code=github_status,
                    json=lambda: {
                        "permission": github_permission,
                        "id": 1,
                        "owner": {"id": 2},
                        "created_at": "2020-01-01T00:00:00Z",
                    },
                    headers={},
                    text=github_text,
                ),
            ),
        ):
            return app.projects.get_project(
                session=db,
                owner_name=f"org{suffix}",
                project_name=f"org-proj-{suffix}",
                current_user=user,
            ).current_user_access

    def join_org(user: User, role: str) -> None:
        db.add(UserOrgMembership(user=user, org=org, role_id=ROLE_IDS[role]))
        db.commit()
        db.refresh(user)

    # A collaborator on the repo outside the org gets access from GitHub, and
    # keeps it after joining the org as a plain member
    collaborator = make_user("collab")
    assert access(collaborator) == "write"
    join_org(collaborator, "write")
    assert access(collaborator) == "write"
    # As does a member whose access on GitHub hasn't been looked up yet
    member = make_user("member")
    join_org(member, "read")
    assert access(member) == "write"
    # If GitHub can't answer, they can only read, but it's asked again
    early = make_user("early")
    join_org(early, "read")
    github_status = 503
    assert access(early) == "read"
    with (
        patch("app.users.get_github_token", return_value="t"),
        patch(
            "app.projects.requests.get",
            side_effect=requests.ConnectionError("down"),
        ),
    ):
        project_found = app.projects.get_project(
            session=db,
            owner_name=f"org{suffix}",
            project_name=f"org-proj-{suffix}",
            current_user=early,
        )
        assert project_found.current_user_access == "read"
    github_status = 200
    assert access(early) == "write"
    # A member with no access on GitHub can still read, both when it's looked
    # up and once it's cached, unless granted more on the hub
    github_permission = "none"
    reader = make_user("reader")
    join_org(reader, "write")
    assert access(reader) == "read"
    assert access(reader) == "read"
    grant = db.get(UserProjectAccess, (reader.id, project.id))
    assert grant is not None
    grant.role_id = ROLE_IDS["write"]
    db.add(grant)
    db.commit()
    assert access(reader) == "write"
    # What GitHub said is checked again after a day, but kept if it can't
    # answer, e.g., since the app isn't installed on the repo anymore
    outsider = make_user("outsider")
    github_permission = "write"
    assert access(outsider) == "write"
    github_permission = "none"
    assert access(outsider) == "write"

    def make_old(user: User) -> None:
        row = db.get(UserProjectAccess, (user.id, project.id))
        assert row is not None
        row.updated = utcnow() - timedelta(days=2)
        db.add(row)
        db.commit()

    for github_status, github_text in [
        (503, ""),
        (401, "Bad credentials"),
        (403, "Resource not accessible by integration"),
        (403, "You have exceeded a secondary rate limit"),
    ]:
        make_old(outsider)
        assert access(outsider) == "write"
    # Not asking again right away
    github_status, github_text = 200, ""
    assert access(outsider) == "write"
    make_old(outsider)
    make_old(member)
    with pytest.raises(HTTPException) as e:
        access(outsider)
    assert e.value.status_code == 403
    assert access(member) == "read"
    # Nor does it matter for a role granted on the hub
    make_old(reader)
    assert access(reader) == "write"
    # GitHub refusing since they can't push is an answer
    github_permission = "write"
    pusher = make_user("pusher")
    assert access(pusher) == "write"
    github_status = 403
    github_text = "Must have push access to view collaborator permission."
    make_old(pusher)
    with pytest.raises(HTTPException) as e:
        access(pusher)
    assert e.value.status_code == 403
    github_status, github_text, github_permission = 200, "", "none"
    # An org admin has full access whatever GitHub says
    admin = make_user("admin")
    join_org(admin, "admin")
    assert access(admin) == "owner"
    # And someone outside the org with no access on GitHub gets none
    with pytest.raises(HTTPException) as e:
        access(make_user("stranger"))
    assert e.value.status_code == 403


def test_get_project_checks_github_repo_by_id(db: Session) -> None:
    from types import SimpleNamespace
    from typing import Any
    from unittest.mock import patch

    import requests
    from fastapi import HTTPException

    from app import users
    from app.models import User, UserCreate, UserProjectAccess

    suffix = uuid.uuid4().hex[:8]
    base_id = uuid.uuid4().int % 10**12

    def make_user(name: str, github_id: int) -> User:
        user = users.create_user(
            session=db,
            user_create=UserCreate(
                email=f"{name}{suffix}@example.com",
                password="UserPassword123",
                account_name=f"{name}{suffix}",
                github_username=f"{name}{suffix}",
            ),
        )
        user.account.github_id = github_id
        db.add(user.account)
        db.commit()
        return user

    owner = make_user("owner", base_id)
    user = make_user("user", base_id + 1)
    name = f"by-id-{suffix}"
    repo = f"owner{suffix}/{name}"
    project = Project(
        name=name,
        title="By ID",
        git_repo_url=f"https://github.com/{repo}",
        owner_account_id=owner.account.id,
    )
    db.add(project)
    db.commit()
    created = project.created
    assert created is not None
    # What GitHub has, as repos by ID, with who can do what in each
    repos: dict[int, dict[str, Any]] = {}
    names: dict[str, int] = {}
    asked_with: list[str] = []
    is_public_repo = False

    def fake_get(
        url: str, headers: dict[str, str], timeout: int
    ) -> SimpleNamespace:
        token = headers["Authorization"].removeprefix("Bearer ")
        if token not in asked_with:
            asked_with.append(token)
        path = url.removeprefix("https://api.github.com/")
        parts = path.split("/")
        if parts[0] == "repositories":
            repo_id: int | None = int(parts[1])
        else:
            repo_id = names.get("/".join(parts[1:3]))
        info = repos.get(repo_id or 0)
        if info is None or token in info.get("hidden_from", []):
            return SimpleNamespace(
                status_code=404, json=dict, text="", headers={}
            )
        if parts[-1] == "permission":
            body = {
                "permission": info["access"].get(parts[-2], "none"),
                "user": {"id": info.get("answer_id", base_id + 1)},
            }
        else:
            body = {
                "id": repo_id,
                "full_name": info.get("full_name", repo),
                "owner": {"id": info["owner_id"]},
                "created_at": info["created_at"],
            }
        return SimpleNamespace(
            status_code=200, json=lambda: body, text="", headers={}
        )

    def access(token: str | Exception = "user") -> str | None:
        row = db.get(UserProjectAccess, (user.id, project.id))
        if row is not None:
            row.updated = utcnow() - timedelta(days=2)
            db.add(row)
            db.commit()
        with (
            patch("app.users.get_github_token", side_effect=[token]),
            patch("app.projects.requests.get", side_effect=fake_get),
            patch("app.github.get_app_installation_token", return_value="app"),
            patch("app.github.repo_is_public", return_value=is_public_repo),
        ):
            try:
                return app.projects.get_project(
                    session=db,
                    owner_name=f"owner{suffix}",
                    project_name=name,
                    current_user=user,
                ).current_user_access
            except HTTPException as e:
                assert e.status_code == 403
                return None

    def save_repo_id(allow_moved: bool = False) -> bool:
        with patch("app.projects.requests.get", side_effect=fake_get):
            return app.projects.save_github_repo_id(
                session=db,
                project=project,
                token="app",
                allow_moved=allow_moved,
            )

    def set_ids(owner_github_id: int | None, repo_id: int | None) -> None:
        owner.account.github_id = owner_github_id
        project.github_repo_id = repo_id
        db.add(owner.account)
        db.add(project)
        db.commit()

    username = f"user{suffix}"
    # Before the repo's ID is known, one that isn't its owner's says nothing,
    # however old it is
    names[repo] = 1
    repos[1] = {
        "owner_id": base_id + 1,
        "access": {username: "admin"},
        "created_at": "2020-01-01T00:00:00Z",
    }
    assert access() is None
    assert not save_repo_id()
    assert not save_repo_id(allow_moved=True)
    # Nor one newer than the project, if it's not known who its owner is
    set_ids(None, None)
    repos[1]["created_at"] = (
        f"{created + timedelta(days=1):%Y-%m-%dT%H:%M:%S}Z"
    )
    assert access() is None
    assert not save_repo_id()
    repos[1]["created_at"] = "2020-01-01T00:00:00Z"
    assert access() == "admin"
    db.refresh(project)
    assert project.github_repo_id == 1
    # One that's been transferred is only taken when that's allowed
    set_ids(base_id, None)
    repos[1]["full_name"] = f"other/{name}"
    assert not save_repo_id()
    assert save_repo_id(allow_moved=True)
    set_ids(base_id, None)
    repos[1] = {
        "owner_id": base_id,
        "access": {username: "write"},
        "created_at": "2020-01-01T00:00:00Z",
    }
    assert access() == "write"
    # Another repo with its name says nothing about it
    names[repo] = 2
    repos[2] = {
        "owner_id": base_id + 1,
        "access": {username: "admin"},
        "created_at": "2020-01-01T00:00:00Z",
    }
    assert access() == "write"
    del repos[1]
    assert access() is None
    # Unless it's the same owner's, who made it again
    repos[2]["owner_id"] = base_id
    assert access() == "admin"
    db.refresh(project)
    assert project.github_repo_id == 2
    # An answer about someone else, who has their old username, isn't theirs
    repos[2]["answer_id"] = base_id + 5
    assert access() is None
    del repos[2]["answer_id"]
    assert access() == "admin"
    # The app is asked if their own token can't be used, unless that's from
    # GitHub being down
    no_token = HTTPException(401, "GitHub token refresh failed")
    cases: list[tuple[Exception, list[str]]] = [
        (no_token, ["app"]),
        (HTTPException(502, "Couldn't reach GitHub"), []),
        (requests.ConnectionError("down"), []),
    ]
    for error, expected in cases:
        asked_with.clear()
        assert access(error) == "admin"
        assert asked_with == expected
    repos[2]["access"] = {}
    assert access(no_token) is None

    def set_cached(github_access: str | None) -> None:
        row = db.get(UserProjectAccess, (user.id, project.id))
        assert row is not None
        row.github_access = github_access
        db.add(row)
        db.commit()

    # It isn't asked about someone who had no access, and that anyone can
    # read a public repo doesn't let them read a project that isn't
    repos[2] |= {"access": {username: "read"}, "hidden_from": ["user"]}
    asked_with.clear()
    assert access() is None
    assert asked_with == ["user"]
    for is_public_repo, level in [(False, "read"), (True, None)]:
        set_cached("write")
        assert access() == level
    # Nor about someone it isn't certain of
    set_cached("write")
    user.account.github_id = None
    db.add(user.account)
    db.commit()
    asked_with.clear()
    assert access(no_token) == "write"
    assert asked_with == []
    set_cached(None)
    # A submodule's repo can be someone else's than the project's it's in, so
    # it only has to be as old as it is
    submodule = Project(
        subproject_name="lib",
        superproject_id=project.id,
        title="Lib",
        git_repo_url=f"https://github.com/other{suffix}/lib",
        owner_account_id=owner.account.id,
    )
    db.add(submodule)
    db.commit()
    names[f"other{suffix}/lib"] = 3
    repos[3] = {
        "owner_id": base_id + 7,
        "access": {username: "admin"},
        "created_at": "2020-01-01T00:00:00Z",
        "full_name": f"other{suffix}/lib",
    }
    for repo_id in [None, 3]:
        submodule.github_repo_id = repo_id
        db.add(submodule)
        db.commit()
        submodule.current_user_access = None
        with (
            patch("app.users.get_github_token", return_value="user"),
            patch("app.projects.requests.get", side_effect=fake_get),
        ):
            app.projects._resolve_github_collaborator_access(
                session=db, project=submodule, current_user=user
            )
        assert submodule.current_user_access == "admin"
        db.delete(db.get(UserProjectAccess, (user.id, submodule.id)))
        db.commit()
    submodule.github_repo_id = None
    with patch("app.projects.requests.get", side_effect=fake_get):
        assert app.projects.save_github_repo_id(
            session=db, project=submodule, token="app"
        )
    # Nobody's asked about for someone who has no GitHub account
    user.account.github_name = None
    db.add(user.account)
    db.commit()
    repos[2]["access"] = {"None": "admin"}
    asked_with.clear()
    assert access(no_token) is None
    assert asked_with == []


def test_get_project_survives_a_concurrent_access_insert(db: Session) -> None:
    # Two requests resolving the same user's access don't 500 one of them.
    # Regression: the unique violation was caught, but the handler logged
    # ``current_user.id`` before rolling back. A failed flush expires every
    # attribute and refuses to load one back until the rollback, so reading it
    # raised PendingRollbackError out of the handler -- which is what a burst
    # of requests for one project (a page load) actually hit.
    from types import SimpleNamespace
    from unittest.mock import patch

    from sqlmodel import Session as SQLSession

    from app import users
    from app.db import engine
    from app.models import UserCreate, UserProjectAccess

    suffix = uuid.uuid4().hex[:8]
    owner = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"owner-{suffix}@example.com",
            password="OwnerPassword123",
            account_name=f"owner{suffix}",
            github_username=f"owner{suffix}",
        ),
    )
    viewer = users.create_user(
        session=db,
        user_create=UserCreate(
            email=f"viewer-{suffix}@example.com",
            password="ViewerPassword123",
            account_name=f"viewer{suffix}",
            github_username=f"viewer{suffix}",
        ),
    )
    project = Project(
        name=f"race-{suffix}",
        title="Race",
        git_repo_url=f"https://github.com/owner{suffix}/race-{suffix}",
        github_repo_id=1,
        owner_account_id=owner.account.id,
        is_public=True,
    )
    db.add(project)
    db.commit()
    db.refresh(project)
    project_id = project.id
    viewer_id = viewer.id

    def insert_the_row_first(*args, **kwargs):
        """Stand in for the request that wins the race."""
        with SQLSession(engine) as other:
            other.add(
                UserProjectAccess(
                    project_id=project_id,
                    user_id=viewer_id,
                    github_access="write",
                )
            )
            other.commit()
        return SimpleNamespace(
            status_code=200,
            json=lambda: {
                "permission": "write",
                "id": 1,
                "owner": {"id": 2},
                "created_at": "2020-01-01T00:00:00Z",
            },
        )

    try:
        with (
            patch("app.projects.requests.get", insert_the_row_first),
            patch(
                "app.projects.app.users.get_github_token",
                return_value="gh-token",
            ),
        ):
            found = app.projects.get_project(
                session=db,
                owner_name=f"owner{suffix}",
                project_name=f"race-{suffix}",
                current_user=viewer,
                min_access_level="read",
            )
        # Losing the race is a no-op, not an error, and the answer is still
        # the access we resolved
        assert found.current_user_access == "write"
        # The session is usable afterwards, which it isn't until the rollback
        assert db.exec(select(Project).where(Project.id == project_id)).first()
    finally:
        for row in db.exec(
            select(UserProjectAccess).where(
                UserProjectAccess.project_id == project_id
            )
        ).all():
            db.delete(row)
        db.delete(project)
        db.commit()


def test_get_contents_from_repo_at_given_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Keep this test focused on Git ref behavior, not DVC/object storage.
    monkeypatch.setattr(
        app.projects, "expand_dvc_lock_outs", lambda *a, **k: {}
    )
    project = _make_project()
    repo, ref_v1 = _init_repo(tmp_path / "repo")
    item_latest = app.projects.get_contents_from_repo(
        project=project, repo=repo, path="notes.txt", current_user=None
    )
    assert item_latest.content is not None
    assert (
        base64.b64decode(item_latest.content).decode().strip() == "version-two"
    )
    item_v1 = app.projects.get_contents_from_repo(
        project=project,
        repo=repo,
        path="notes.txt",
        ref=ref_v1,
        current_user=None,
    )
    assert item_v1.content is not None
    assert base64.b64decode(item_v1.content).decode().strip() == "version-one"
    root_latest = app.projects.get_contents_from_repo(
        project=project, repo=repo, current_user=None
    )
    latest_names = {item.name for item in (root_latest.dir_items or [])}
    assert "new-file.txt" in latest_names
    root_v1 = app.projects.get_contents_from_repo(
        project=project, repo=repo, ref=ref_v1, current_user=None
    )
    v1_names = {item.name for item in (root_v1.dir_items or [])}
    assert "new-file.txt" not in v1_names


def test_get_contents_dvc_pointer_files_shown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Files tracked by standalone .dvc pointer files appear in directory
    listings with storage='dvc', and their .dvc pointer sibling remains
    visible as a git-tracked file.
    """
    monkeypatch.setattr(
        app.projects, "expand_dvc_lock_outs", lambda *a, **k: {}
    )
    project = _make_project()
    repo_dir = tmp_path / "repo"
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    # Create a .dvc pointer file for a file in a subdirectory
    figures_dir = repo_dir / "figures"
    figures_dir.mkdir()
    dvc_pointer = figures_dir / "plot.png.dvc"
    dvc_pointer.write_text(
        "outs:\n"
        "- md5: abc123def456abc123def456abc12345\n"
        "  size: 42000\n"
        "  path: plot.png\n"
    )
    # Also add a regular git-tracked file
    (repo_dir / "README.md").write_text("# Project\n")
    repo.git.add(["."])
    repo.git.commit(["-m", "Add files"])
    # Root listing: figures/ dir should appear
    root_item = app.projects.get_contents_from_repo(
        project=project, repo=repo, current_user=None
    )
    root_names = {item.name for item in (root_item.dir_items or [])}
    assert "figures" in root_names
    assert "README.md" in root_names
    # figures/ listing: both plot.png (DVC) and plot.png.dvc (git) appear
    figures_item = app.projects.get_contents_from_repo(
        project=project, repo=repo, path="figures", current_user=None
    )
    figures_by_name = {
        item.name: item for item in (figures_item.dir_items or [])
    }
    assert "plot.png" in figures_by_name, (
        "DVC-tracked file should appear without .dvc suffix"
    )
    assert "plot.png.dvc" in figures_by_name, (
        ".dvc pointer file should still appear as a git-tracked entry"
    )
    dvc_entry = figures_by_name["plot.png"]
    assert dvc_entry.storage == "dvc"
    assert dvc_entry.size == 42000
    assert dvc_entry.type == "file"
    git_entry = figures_by_name["plot.png.dvc"]
    assert git_entry.storage == "git"


def test_get_contents_dvc_pointer_renamed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A .dvc pointer whose filename differs from outs[0].path is resolved correctly."""
    monkeypatch.setattr(
        app.projects, "expand_dvc_lock_outs", lambda *a, **k: {}
    )
    project = _make_project()
    repo_dir = tmp_path / "repo"
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    figures_dir = repo_dir / "figures"
    figures_dir.mkdir()
    # Pointer filename (old_plot.png.dvc) differs from the tracked path (plot.png)
    dvc_pointer = figures_dir / "old_plot.png.dvc"
    dvc_pointer.write_text(
        "outs:\n"
        "- md5: abc123def456abc123def456abc12345\n"
        "  size: 7777\n"
        "  path: plot.png\n"
    )
    repo.git.add(["."])
    repo.git.commit(["-m", "Add renamed pointer"])
    figures_item = app.projects.get_contents_from_repo(
        project=project, repo=repo, path="figures", current_user=None
    )
    figures_by_name = {
        item.name: item for item in (figures_item.dir_items or [])
    }
    assert "plot.png" in figures_by_name, (
        "DVC-tracked path from outs[0].path should appear, not stripped pointer name"
    )
    assert figures_by_name["plot.png"].storage == "dvc"
    assert figures_by_name["plot.png"].size == 7777


def test_get_contents_dvc_pointer_dir_shown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A .dvc pointer file whose md5 ends in '.dir' produces a dir entry."""
    monkeypatch.setattr(
        app.projects, "expand_dvc_lock_outs", lambda *a, **k: {}
    )
    project = _make_project()
    repo_dir = tmp_path / "repo"
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    # .dvc pointer for a directory (md5 ends with .dir)
    dvc_pointer = repo_dir / "data.dvc"
    dvc_pointer.write_text(
        "outs:\n"
        "- md5: abc123def456abc123def456abc12345.dir\n"
        "  size: 99999\n"
        "  nfiles: 5\n"
        "  path: data\n"
    )
    repo.git.add(["data.dvc"])
    repo.git.commit(["-m", "Add data.dvc pointer"])
    root_item = app.projects.get_contents_from_repo(
        project=project, repo=repo, current_user=None
    )
    items_by_name = {item.name: item for item in (root_item.dir_items or [])}
    assert "data" in items_by_name, (
        "DVC-tracked directory should appear without .dvc suffix"
    )
    data_entry = items_by_name["data"]
    assert data_entry.storage == "dvc"
    assert data_entry.type == "dir"
    assert data_entry.size == 99999


def test_declared_paths_with_leading_dot_slash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A path declared as "./paper/main.pdf" in calkit.yaml still matches its
    "paper/main.pdf" DVC out.
    """
    monkeypatch.setattr(
        app.projects,
        "expand_dvc_lock_outs",
        lambda *a, **k: {
            "paper/main.pdf": {
                "path": "paper/main.pdf",
                "md5": "604e8206a831104ebcbafc886d81337f",
                "size": 274278,
                "type": "file",
                "dirname": "paper",
                "stage": "build-paper",
            }
        },
    )
    monkeypatch.setattr(app.projects, "find_md5_object", lambda **kwargs: None)
    project = _make_project()
    repo_dir = tmp_path / "repo"
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    (repo_dir / "calkit.yaml").write_text(
        "publications:\n"
        "  - path: ./paper/main.pdf\n"
        "    title: A paper\n"
        "    stage: build-paper\n"
        "figures:\n"
        "  - path: ./figures/plot.png\n"
        "    title: A figure\n"
        "showcase:\n"
        "  - figure: ./figures/plot.png\n"
        "results:\n"
        "  - path: results/fit.json\n"
        "    name: slope\n"
    )
    (repo_dir / "results").mkdir()
    (repo_dir / "results" / "fit.json").write_text('{"slope": 1.2}')
    (repo_dir / "dvc.lock").write_text(
        "schema: '2.0'\n"
        "stages:\n"
        "  build-paper:\n"
        "    cmd: calkit latex build paper/main.tex\n"
        "    outs:\n"
        "    - path: paper/main.pdf\n"
        "      md5: 604e8206a831104ebcbafc886d81337f\n"
        "      size: 274278\n"
    )
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Add metadata"])
    # The publication resolves to its DVC out whether it's requested by the
    # path as declared or by the normalized one
    for path in ["./paper/main.pdf", "paper/main.pdf"]:
        item = app.projects.get_contents_from_repo(
            project=project, repo=repo, path=path, current_user=None
        )
        assert item.path == "paper/main.pdf"
        assert item.storage == "dvc"
        assert item.size == 274278
        assert item.stage == "build-paper"
        assert item.calkit_object is not None
        assert item.calkit_object["title"] == "A paper"
        assert item.calkit_object["kind"] == "publication"
    # A declared result is one too
    item = app.projects.get_contents_from_repo(
        project=project, repo=repo, path="results/fit.json", current_user=None
    )
    assert item.calkit_object is not None
    assert item.calkit_object["kind"] == "result"
    # Declared metadata comes back with normalized paths, so everything
    # downstream keys artifacts the same way DVC and Git do
    ck_info = app.projects.get_ck_info_for_ref(project=project, repo=repo)
    assert ck_info["publications"][0]["path"] == "paper/main.pdf"
    assert ck_info["figures"][0]["path"] == "figures/plot.png"
    assert ck_info["showcase"][0]["figure"] == "figures/plot.png"
    # Lookups by the normalized path find the declared publication
    pub = app.projects.get_publication_from_repo(
        project=project, repo=repo, path="paper/main.pdf", current_user=None
    )
    assert pub.path == "paper/main.pdf"
    assert pub.storage == "dvc"
    assert pub.stage == "build-paper"


def test_get_contents_with_reference_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        app.projects, "expand_dvc_lock_outs", lambda *a, **k: {}
    )
    project = _make_project()
    repo_dir = tmp_path / "repo"
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    (repo_dir / "calkit.yaml").write_text(
        "references:\n"
        "  - path: references.bib\n"
        "    files:\n"
        "      smith2020: refs/smith2020.pdf\n"
        "      jones2021: refs/jones2021.pdf\n"
    )
    (repo_dir / "references.bib").write_text("")
    (repo_dir / "README.md").write_text("# Project\n")
    (repo_dir / "refs").mkdir()
    (repo_dir / "refs" / "smith2020.pdf").write_bytes(b"%PDF-1.4")
    (repo_dir / "refs" / "jones2021.pdf").write_bytes(b"%PDF-1.4")
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Add references"])
    # The root still lists the root, not a collection's last file
    root = app.projects.get_contents_from_repo(
        project=project, repo=repo, current_user=None
    )
    assert root.type == "dir"
    assert root.path == ""
    assert {item.name for item in root.dir_items or []} == {
        "README.md",
        "calkit.yaml",
        "references.bib",
        "refs",
    }
    # As does a folder
    refs = app.projects.get_contents_from_repo(
        project=project, repo=repo, path="refs", current_user=None
    )
    assert refs.type == "dir"
    by_name = {item.name: item for item in refs.dir_items or []}
    assert set(by_name) == {"jones2021.pdf", "smith2020.pdf"}
    ck_obj = by_name["smith2020.pdf"].calkit_object
    assert ck_obj is not None
    assert ck_obj["kind"] == "references item file"
    assert ck_obj["key"] == "smith2020"
    assert ck_obj["references_path"] == "references.bib"
    # And a file is the one asked for
    item = app.projects.get_contents_from_repo(
        project=project, repo=repo, path="README.md", current_user=None
    )
    assert item.path == "README.md"


def test_get_notebook_from_repo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from fastapi import HTTPException

    monkeypatch.setattr(
        app.projects, "expand_dvc_lock_outs", lambda *a, **k: {}
    )
    project = _make_project()
    repo_dir = tmp_path / "repo"
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    # A notebook declared only as a jupyter-notebook pipeline stage, plus one
    # declared in the notebooks list, and one that's simply committed
    (repo_dir / "calkit.yaml").write_text(
        "pipeline:\n"
        "  stages:\n"
        "    report:\n"
        "      kind: jupyter-notebook\n"
        "      notebook_path: notebooks/report.ipynb\n"
        "notebooks:\n"
        "  - path: notebooks/declared.ipynb\n"
        "    title: Declared notebook\n"
    )
    nb_dir = repo_dir / "notebooks"
    nb_dir.mkdir()
    for name in ["report.ipynb", "declared.ipynb", "raw.ipynb"]:
        (nb_dir / name).write_text('{"cells": [], "nbformat": 4}\n')
    # Only the stage notebook has an HTML export committed
    html_dir = repo_dir / ".calkit" / "notebooks" / "html" / "notebooks"
    html_dir.mkdir(parents=True)
    (html_dir / "report.html").write_text("<html>report</html>\n")
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Add notebooks"])
    # The stage-only notebook resolves, prefers its HTML export, and gets its
    # stage attached
    nb = app.projects.get_notebook_from_repo(
        project=project,
        repo=repo,
        path="notebooks/report.ipynb",
        current_user=None,
    )
    assert nb.path == "notebooks/report.ipynb"
    assert nb.stage == "report"
    assert nb.output_format == "html"
    assert nb.content is not None
    assert "report" in base64.b64decode(nb.content).decode()
    # A declared notebook keeps its metadata, and with no HTML export falls
    # back to the raw notebook
    nb = app.projects.get_notebook_from_repo(
        project=project,
        repo=repo,
        path="notebooks/declared.ipynb",
        current_user=None,
    )
    assert nb.title == "Declared notebook"
    assert nb.stage is None
    assert nb.output_format == "notebook"
    # An undeclared notebook with no stage still resolves
    nb = app.projects.get_notebook_from_repo(
        project=project,
        repo=repo,
        path="notebooks/raw.ipynb",
        current_user=None,
    )
    assert nb.output_format == "notebook"
    # A path that doesn't exist is a 404
    with pytest.raises(HTTPException) as exc_info:
        app.projects.get_notebook_from_repo(
            project=project,
            repo=repo,
            path="notebooks/nope.ipynb",
            current_user=None,
        )
    assert exc_info.value.status_code == 404


def test_read_app_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        app.projects, "expand_dvc_lock_outs", lambda *a, **k: {}
    )
    monkeypatch.setattr(app.projects, "find_md5_object", lambda **kwargs: None)
    project = _make_project()
    repo_dir = tmp_path / "repo"
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    (repo_dir / "app").mkdir()
    (repo_dir / "app" / "index.html").write_text("<h1>app</h1>")
    (repo_dir / "app" / "assets").mkdir()
    (repo_dir / "app" / "assets" / "main.js").write_text("export default 1")
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Add app"])
    # A secret next to the checkout, i.e., what a traversal would reach
    (tmp_path / "secret.txt").write_text("password")
    read = app.projects.read_app_file
    assert (
        read(project=project, repo=repo, dir_path="app", rel_path="index.html")
        == b"<h1>app</h1>"
    )
    assert (
        read(
            project=project,
            repo=repo,
            dir_path="app",
            rel_path="assets/main.js",
        )
        == b"export default 1"
    )
    # Paths are normalized rather than passed through, so a request that
    # walks back into the app's own directory still resolves
    assert (
        read(
            project=project,
            repo=repo,
            dir_path="app",
            rel_path="assets/../index.html",
        )
        == b"<h1>app</h1>"
    )
    # Neither the declared app directory nor the requested path may leave the
    # repo. dir_path comes from the project's own calkit.yaml, and reads go
    # through the checkout directly, so an unchecked '..' would hand back any
    # file on the server.
    for dir_path, rel_path in [
        ("app", "../../secret.txt"),
        ("app", "/etc/passwd"),
        ("../", "secret.txt"),
        ("app/../..", "secret.txt"),
        ("/etc", "passwd"),
        ("app", ""),
    ]:
        assert (
            read(
                project=project,
                repo=repo,
                dir_path=dir_path,
                rel_path=rel_path,
            )
            is None
        ), (dir_path, rel_path)
    # A symlink out of the tree reads whatever it points at, so it's refused
    # the same way it is when browsing files
    (repo_dir / "app" / "leak.html").symlink_to(tmp_path / "secret.txt")
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Add symlink"])
    assert (
        read(project=project, repo=repo, dir_path="app", rel_path="leak.html")
        is None
    )


def test_get_notebook_from_repo_marimo(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        app.projects, "expand_dvc_lock_outs", lambda *a, **k: {}
    )
    project = _make_project()
    repo_dir = tmp_path / "repo"
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    (repo_dir / "calkit.yaml").write_text(
        "pipeline:\n"
        "  stages:\n"
        "    build-app:\n"
        "      kind: marimo\n"
        "      environment: py\n"
        "      notebook_path: notebook.py\n"
        "      output_path: app\n"
        "apps:\n"
        "  explorer:\n"
        "    kind: static-html\n"
        "    path: app/index.html\n"
        "    stage: build-app\n"
    )
    (repo_dir / "notebook.py").write_text(
        'import marimo\n__generated_with = "0.19.4"\napp = marimo.App()\n'
    )
    # A plain script that mentions marimo is not a notebook to show source for
    (repo_dir / "helper.py").write_text("# helpers for marimo\nx = 1\n")
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Add marimo notebook"])
    nb = app.projects.get_notebook_from_repo(
        project=project, repo=repo, path="notebook.py", current_user=None
    )
    # The stage runs the notebook, so it links even though its kind isn't
    # jupyter-notebook
    assert nb.stage == "build-app"
    # That stage builds an app, so the notebook points at it
    assert nb.app == "explorer"
    # There's no executed copy of a marimo notebook to render, so its source
    # is what gets shown
    assert nb.output_format == "source"
    assert nb.content is not None
    assert "marimo.App()" in base64.b64decode(nb.content).decode()
    nb = app.projects.get_notebook_from_repo(
        project=project, repo=repo, path="helper.py", current_user=None
    )
    assert nb.output_format != "source"
    assert nb.stage is None
    assert nb.app is None


def test_link_notebook_to_stage_and_app() -> None:
    ck_info = {
        "pipeline": {
            "stages": {
                "report": {
                    "kind": "jupyter-notebook",
                    "notebook_path": "notebooks/report.ipynb",
                },
                "build-app": {
                    "kind": "marimo",
                    "notebook_path": "notebook.py",
                },
                "simulate": {"kind": "python-script", "script_path": "run.py"},
                "analysis": {
                    "kind": "quarto",
                    "target_path": "analysis.ipynb",
                    "wdir": "paper",
                    "outputs": [
                        "analysis.pdf",
                        {"path": "site/analysis.html", "storage": "git"},
                    ],
                },
                "slides": {"kind": "quarto", "target_path": "slides.qmd"},
            }
        },
        "apps": {"explorer": {"path": "app/index.html", "stage": "build-app"}},
    }
    # A marimo stage ties to its notebook the same way a jupyter-notebook
    # stage does, and that stage builds an app
    nb: dict = {"path": "notebook.py"}
    app.projects.link_notebook_to_stage_and_app(nb, ck_info)
    assert nb["stage"] == "build-app"
    assert nb["app"] == "explorer"
    # A stage that produces no app leaves the notebook without one
    nb = {"path": "notebooks/report.ipynb"}
    app.projects.link_notebook_to_stage_and_app(nb, ck_info)
    assert nb["stage"] == "report"
    assert "app" not in nb
    # A notebook no stage runs stays unlinked, and a script isn't a notebook
    for path in ["notebooks/orphan.ipynb", "run.py"]:
        nb = {"path": path}
        app.projects.link_notebook_to_stage_and_app(nb, ck_info)
        assert nb == {"path": path}
    # A stage declared in calkit.yaml wins nothing over one already set
    nb = {"path": "notebook.py", "stage": "hand-written"}
    app.projects.link_notebook_to_stage_and_app(nb, ck_info)
    assert nb["stage"] == "hand-written"
    # Nothing blows up on a project with no pipeline or apps
    nb = {"path": "notebook.py"}
    app.projects.link_notebook_to_stage_and_app(nb, {})
    assert nb == {"path": "notebook.py"}
    # A notebook Quarto renders, found from the stage's wdir, is shown as its
    # HTML output, else the page beside it, else an executed copy
    nb = {"path": "paper/analysis.ipynb"}
    app.projects.link_notebook_to_stage_and_app(nb, ck_info)
    assert nb["stage"] == "analysis"
    assert app.projects.get_notebook_html_paths(nb, ck_info) == [
        "paper/site/analysis.html",
        "paper/analysis.html",
        ".calkit/notebooks/html/paper/analysis.html",
    ]
    # One a notebook stage runs only has its executed copy
    nb = {"path": "notebooks/report.ipynb", "stage": "report"}
    assert app.projects.get_notebook_html_paths(nb, {}) == [
        ".calkit/notebooks/html/notebooks/report.html"
    ]


def test_notebooks_from_ck_info() -> None:
    # The shape petebachant/nacafoil-openfoam uses: a marimo notebook that
    # only the pipeline names, with no `notebooks` section at all
    ck_info = {
        "pipeline": {
            "stages": {
                "plot-clcd": {
                    "kind": "python-script",
                    "script_path": "scripts/plot-clcd.py",
                },
                "app": {
                    "kind": "marimo-html-wasm",
                    "notebook_path": "notebook.py",
                    "output_dir": "app",
                },
            }
        }
    }
    assert app.projects.notebooks_from_ck_info(ck_info) == [
        {"path": "notebook.py"}
    ]
    # A declared notebook keeps its metadata rather than being duplicated by
    # the stage that runs it
    ck_info["notebooks"] = [
        {"path": "notebook.py", "title": "NACA 0012 explorer"},
        {"path": "notebooks/scratch.ipynb"},
    ]
    assert app.projects.notebooks_from_ck_info(ck_info) == [
        {"path": "notebook.py", "title": "NACA 0012 explorer"},
        {"path": "notebooks/scratch.ipynb"},
    ]
    # A project with nothing to list, and malformed entries, come back empty
    # rather than raising
    assert app.projects.notebooks_from_ck_info({}) == []
    assert app.projects.notebooks_from_ck_info({"notebooks": "nope"}) == []
    assert (
        app.projects.notebooks_from_ck_info(
            {"notebooks": [None, {"title": "No path"}]}
        )
        == []
    )


def test_find_notebook_paths_in_tree(tmp_path: Path) -> None:
    repo_dir = tmp_path / "repo"
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    (repo_dir / "top.ipynb").write_text("{}")
    (repo_dir / "notebooks").mkdir()
    (repo_dir / "notebooks" / "nested.ipynb").write_text("{}")
    (repo_dir / "notebooks" / "notes.md").write_text("hi")
    # Hidden directories hold cleaned/executed copies and virtualenvs, none
    # of which are the project's own notebooks
    (repo_dir / ".ipynb_checkpoints").mkdir()
    (repo_dir / ".ipynb_checkpoints" / "top-checkpoint.ipynb").write_text("{}")
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Add notebooks"])
    main_sha = repo.head.commit.hexsha
    tree = app.projects.get_repo_tree_for_ref(repo, None)
    assert app.projects.find_notebook_paths_in_tree(tree) == [
        "notebooks/nested.ipynb",
        "top.ipynb",
    ]
    # A notebook added on another branch belongs to that ref only, and the
    # working tree is whatever branch the cached clone sits on
    repo.git.checkout(["-b", "other"])
    (repo_dir / "later.ipynb").write_text("{}")
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Add later notebook"])
    other_sha = repo.head.commit.hexsha
    assert app.projects.find_notebook_paths_in_tree(
        app.projects.get_repo_tree_for_ref(repo, other_sha)
    ) == ["later.ipynb", "notebooks/nested.ipynb", "top.ipynb"]
    # The earlier ref doesn't see it, even though the checkout now does
    assert app.projects.find_notebook_paths_in_tree(
        app.projects.get_repo_tree_for_ref(repo, main_sha)
    ) == ["notebooks/nested.ipynb", "top.ipynb"]
    # A symlinked directory pointing back up the tree doesn't hang the walk
    (repo_dir / "loop").symlink_to(repo_dir)
    assert "loop" not in str(
        app.projects.find_notebook_paths_in_tree(
            app.projects.get_repo_tree_for_ref(repo, None)
        )
    )


def test_dvc_outputs_from_tree(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    from app.git import WorkingTree

    # A stage output stored in Git is a file in the tree; one stored with
    # DVC is ignored by Git, so it isn't, and a `dvc add` pointer is
    (tmp_path / "figures").mkdir()
    (tmp_path / "figures" / "plot.png").write_bytes(b"png")
    (tmp_path / "data.csv.dvc").write_text(
        "outs:\n- md5: c3\n  path: data.csv\n"
    )
    lock_outs = {
        "figures/plot.png": {"md5": "a1", "type": "file"},
        "results/big.h5": {"md5": "b2", "type": "file"},
    }
    monkeypatch.setattr(
        app.projects,
        "get_ck_info_and_dvc_outs_from_tree",
        lambda project, tree: SimpleNamespace(dvc_lock_outs=lock_outs),
    )
    outs = app.projects.dvc_outputs_from_tree(
        project=None,  # type: ignore[arg-type]
        tree=WorkingTree(str(tmp_path)),
    )
    assert set(outs) == {"results/big.h5", "data.csv"}
    assert outs["data.csv"]["md5"] == "c3"


def test_drop_stale_lock_stages() -> None:
    from app.dvc import drop_stale_lock_stages

    lock = {
        "schema": "2.0",
        "stages": {
            "baseline-nsys": {"outs": [{"path": "r/b.sqlite", "md5": "live"}]},
            "baseline-nsys-to-sqlite": {
                "outs": [{"path": "r/b.sqlite", "md5": "stale"}]
            },
            "plot@0": {"outs": [{"path": "f/0.png", "md5": "a"}]},
            "plot@1": {"outs": [{"path": "f/1.png", "md5": "b"}]},
            "gone@0": {"outs": [{"path": "f/x.png", "md5": "c"}]},
        },
    }
    dvc_yaml = {"stages": {"baseline-nsys": {}, "plot": {"foreach": [0, 1]}}}
    pruned = drop_stale_lock_stages(lock, dvc_yaml)
    # Live stages stay, foreach instances count under their base name, and
    # the renamed stage's leftover entry is gone, so the path resolves to
    # the live hash
    assert set(pruned["stages"]) == {"baseline-nsys", "plot@0", "plot@1"}
    assert pruned["schema"] == "2.0"
    # Nothing to prune returns the same object; odd inputs pass through
    assert drop_stale_lock_stages(pruned, dvc_yaml) is pruned
    assert drop_stale_lock_stages(lock, {}) is lock
    assert drop_stale_lock_stages({}, dvc_yaml) == {}


def test_find_out_object(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, str, str, list[ProjectStorage]]] = []
    storage = ProjectStorage(backend="s3", fs=None, data_prefix="s3://b/data")

    def fake_lookup(
        owner_name: str,
        project_name: str,
        md5: str,
        storage_locations: list[ProjectStorage],
    ) -> tuple[ProjectStorage, str]:
        calls.append((owner_name, project_name, md5, storage_locations))
        return storage, f"/{owner_name}/{project_name}/{md5}"

    monkeypatch.setattr(app.projects, "find_md5_object", fake_lookup)
    project = _make_project()
    owner = project.owner_account_name
    # A plain output is looked up in the project's own storage locations
    out = {"md5": "abc", "size": 3}
    assert app.projects.find_out_object(
        project, out, [storage], current_user=None
    ) == (
        storage,
        f"/{owner}/project-name/abc",
    )
    assert calls[-1][3] == [storage]
    # An import from another Calkit project is a pointer whose bytes only
    # live in the source project's storage, for those who can read it
    them, reader, other = (create_random_user(db) for _ in range(3))
    them_name = them.account.name
    source = Project(
        name=f"source-{uuid.uuid4().hex[:8]}",
        title="Source",
        git_repo_url="https://github.com/someone/source",
        owner_account_id=them.account.id,
        is_public=False,
    )
    db.add(source)
    db.commit()
    db.add(
        UserProjectAccess(
            user_id=reader.id, project_id=source.id, role_id=ROLE_IDS["read"]
        )
    )
    db.commit()
    source_name = source.address
    out = {"md5": "def", "remote": f"calkit:{them_name}/{source_name}"}
    found = (storage, f"/{them_name}/{source_name}/def")
    n_lookups = len(calls)
    github_lookups: list[tuple[uuid.UUID, str]] = []

    def fake_github_access(
        session: Session, project: Project, current_user: User
    ) -> None:
        github_lookups.append((current_user.id, project.address))
        project.current_user_access = (
            "owner" if current_user.id == them.id else None
        )

    monkeypatch.setattr(
        app.projects, "_resolve_github_collaborator_access", fake_github_access
    )
    # What's worked out for one person isn't used for another
    for user, can_read in [(them, True), (other, False), (None, False)]:
        locations = app.projects.get_import_storage_locations(
            db, them_name, source_name, user
        )
        assert (locations is not None) == can_read
    github_lookups.clear()
    for is_public in (False, True):
        source.is_public = is_public
        db.add(source)
        db.commit()
        for user, can_read in [
            (them, True),
            (reader, True),
            (other, is_public),
            (None, is_public),
        ]:
            assert app.projects.find_out_object(
                project, out, [storage], current_user=user
            ) == (found if can_read else None)
    assert [c[:2] for c in calls[n_lookups:]] == [(them_name, source_name)] * 6
    # GitHub is only asked about a private one
    assert github_lookups == [(other.id, source_name)]
    # It's looked up in the source's storage, not the importing project's
    assert [s.resource for s in calls[-1][3]] == [None]
    assert calls[-1][3] != [storage]
    # A private repo nested in a public project isn't as public
    nested = Project(
        subproject_name="solver",
        superproject_id=source.id,
        title="Solver",
        git_repo_url="https://github.com/someone/solver",
        owner_account_id=them.account.id,
        is_public=True,
    )
    db.add(nested)
    db.commit()
    monkeypatch.setattr(app.github, "repo_is_public", lambda *a: False)
    out = {"md5": "def", "remote": f"calkit:{them_name}/{nested.address}"}
    for user, can_read in [(them, True), (other, False), (None, False)]:
        assert app.projects.find_out_object(
            project, out, [storage], current_user=user
        ) == (
            (storage, f"/{them_name}/{nested.address}/def")
            if can_read
            else None
        )
    # One that's not on the hub has none
    out = {"md5": "def", "remote": "calkit:them/missing", "push": False}
    assert (
        app.projects.find_out_object(
            project, out, [storage], current_user=them
        )
        is None
    )
    # One naming the project itself is its own
    out = {"md5": "def", "remote": f"calkit:{owner}/project-name"}
    assert app.projects.find_out_object(
        project, out, [storage], current_user=None
    ) == (
        storage,
        f"/{owner}/project-name/def",
    )
    assert calls[-1][3] == [storage]
    n_lookups = len(calls)
    # Other remotes (a plain DVC remote name) stay local, and no md5 means
    # nothing to look up
    out = {"md5": "ghi", "remote": "s3"}
    assert app.projects.find_out_object(
        project, out, [storage], current_user=None
    ) == (
        storage,
        f"/{owner}/project-name/ghi",
    )
    assert (
        app.projects.find_out_object(project, {}, [storage], current_user=None)
        is None
    )
    assert [c[:2] for c in calls[n_lookups:]] == [(owner, "project-name")]


def test_dvc_objects_fall_back_through_storage_locations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import json as json_mod

    import app.storage
    from app.dvc import expand_dvc_lock_outs, find_md5_object
    from app.git import get_repo_tree_for_ref

    class _DictFs:
        def __init__(self) -> None:
            self.objects: dict[str, bytes] = {}

        def exists(self, path: str) -> bool:
            return path in self.objects

        def open(self, path: str, mode: str = "rb") -> io.BytesIO:
            if path not in self.objects:
                raise FileNotFoundError(path)
            return io.BytesIO(self.objects[path])

        def size(self, path: str) -> int:
            return len(self.objects[path])

    project = _make_project()
    owner, name = project.owner_account_name, project.name
    # A project switched to HF storage, with older objects still in the
    # hub's own storage
    hf = ProjectStorage(
        backend="hf",
        fs=_DictFs(),
        data_prefix="buckets/ns/b",
        resource=StorageResource(
            name="hf",
            kind="hf-bucket",
            bucket="ns/b",
            owner_account_id=uuid.uuid4(),
            credential_user_id=uuid.uuid4(),
        ),
    )
    internal = ProjectStorage(
        backend="s3", fs=_DictFs(), data_prefix="s3://b/data"
    )
    storage_locations = [hf, internal]
    current = "files/md5/{}/{}"
    dir_md5 = "d0b6bbbdd9a3dcd765978cda2c754fe7.dir"
    in_dir_md5 = "c3dddc7bf94809e09559b0ae327037f7"
    old_md5 = "0ac9de94eb7bc991d60df6d4d8a7553c"
    new_md5 = "604e8206a831104ebcbafc886d81337f"
    both_md5 = "cc7dd8ec500456353f3888c15721c1d4"
    # The .dir object was pushed before the switch, in the legacy layout,
    # and the file in it after
    internal.fs.objects[f"s3://b/data/{owner}/{name}/d0/{dir_md5[2:]}"] = (
        json_mod.dumps([{"relpath": "index.html", "md5": in_dir_md5}])
    ).encode()
    hf.fs.objects[
        hf.make_project_path(
            owner, name, current.format(in_dir_md5[:2], in_dir_md5[2:])
        )
    ] = b"<h1>app</h1>"
    internal.fs.objects[
        internal.make_project_path(
            owner, name, current.format(old_md5[:2], old_md5[2:])
        )
    ] = b"a,b\n"
    hf.fs.objects[
        hf.make_project_path(
            owner, name, current.format(new_md5[:2], new_md5[2:])
        )
    ] = b"png!"
    for st in storage_locations:
        st.fs.objects[
            st.make_project_path(
                owner, name, current.format(both_md5[:2], both_md5[2:])
            )
        ] = b"both"
    # HF buckets have no legacy layout to fall back to
    hf.fs.objects[f"buckets/ns/b/{owner}/{name}/0a/{old_md5[2:]}"] = b"x"
    monkeypatch.setattr(
        app.storage,
        "get_object_url",
        lambda fpath, fname=None, fs=None: f"signed:{fpath}",
    )
    monkeypatch.setattr(
        app.storage, "get_hf_object_url", lambda storage, fpath: f"hf:{fpath}"
    )
    app.dvc._dvc_dir_cache.clear()
    app.projects._ck_dvc_cache.clear()
    # Lookups go through the storage locations in order
    found = find_md5_object(owner, name, both_md5, storage_locations)
    assert found is not None and found[0] is hf
    found = find_md5_object(owner, name, old_md5, storage_locations)
    assert found is not None and found[0] is internal
    assert find_md5_object(owner, name, old_md5, [hf]) is None
    # A directory output expands from the old .dir object, with sizes from
    # wherever each file is
    outs = expand_dvc_lock_outs(
        {"stages": {"build": {"outs": [{"path": "app", "md5": dir_md5}]}}},
        owner_name=owner,
        project_name=name,
        get_sizes=True,
        storage_locations=storage_locations,
    )
    assert outs["app"]["type"] == "dir"
    assert outs["app/index.html"]["md5"] == in_dir_md5
    assert outs["app/index.html"]["size"] == len(b"<h1>app</h1>")
    # Files and URLs come from whichever storage has them, with the
    # project's storage locations looked up when not given
    repo_dir = tmp_path / "repo"
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    for path, md5 in [
        ("data.csv", old_md5),
        ("fig.png", new_md5),
        ("app", dir_md5),
    ]:
        (repo_dir / f"{path}.dvc").write_text(
            f"outs:\n- md5: {md5}\n  size: 4\n  path: {path}\n"
        )
    repo.git.add(["-A"])
    repo.git.commit(["-m", "Track with DVC"])
    tree = get_repo_tree_for_ref(repo, None)
    monkeypatch.setattr(
        app.projects,
        "get_storage_locations_for_project",
        lambda project: storage_locations,
    )
    old_item = app.projects.get_contents_from_tree(
        project=project,
        tree=tree,
        path="data.csv",
        ck_info={},
        dvc_lock_outs={},
        zip_path_map={},
        current_user=None,
    )
    assert old_item.content is not None
    assert base64.b64decode(old_item.content) == b"a,b\n"
    assert old_item.url is not None and old_item.url.startswith("signed:s3://")
    new_item = app.projects.get_contents_from_tree(
        project=project,
        tree=tree,
        path="fig.png",
        ck_info={},
        dvc_lock_outs={},
        zip_path_map={},
        storage_locations=storage_locations,
        current_user=None,
    )
    assert new_item.content is not None
    assert base64.b64decode(new_item.content) == b"png!"
    assert new_item.url == "hf:" + hf.make_project_path(
        owner, name, current.format(new_md5[:2], new_md5[2:])
    )
    assert (
        app.projects.read_app_file(
            project=project, repo=repo, dir_path="app", rel_path="index.html"
        )
        == b"<h1>app</h1>"
    )


def test_dvc_dir_out_resolves_after_being_pushed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import io
    import json as json_mod

    import app.cache
    from app.git import get_repo_tree_for_ref

    class _FakeFs:
        def __init__(self) -> None:
            self.objects: dict[str, bytes] = {}

        def open(self, path: str, mode: str = "rb") -> io.BytesIO:
            if path not in self.objects:
                raise FileNotFoundError(path)
            return io.BytesIO(self.objects[path])

    class _Store:
        def __init__(self) -> None:
            self.data: dict[str, bytes] = {}

        def get(self, key: str) -> bytes | None:
            return self.data.get(key)

        def set(self, key: str, value: bytes, ex: int | None = None) -> None:
            self.data[key] = value

        def delete(self, key: str) -> None:
            self.data.pop(key, None)

    dir_md5 = "cc7dd8ec500456353f3888c15721c1d4.dir"
    file_md5 = "0ac9de94eb7bc991d60df6d4d8a7553c"
    fs = _FakeFs()
    store = _Store()
    monkeypatch.setattr(app.cache, "_client", store)
    monkeypatch.setattr(app.cache, "_client_ready", True)
    internal = ProjectStorage(backend="s3", fs=fs, data_prefix="s3://b/data")
    monkeypatch.setattr(app.projects, "get_internal_storage", lambda: internal)
    app.dvc._dvc_dir_cache.clear()
    app.projects._ck_dvc_cache.clear()
    repo_dir = tmp_path / "repo"
    repo = git.Repo.init(repo_dir)
    repo.git.config(["user.name", "CI Test"])
    repo.git.config(["user.email", "ci-test@example.com"])
    (repo_dir / "dvc.yaml").write_text(
        "stages:\n  app:\n    cmd: build\n    outs:\n    - app\n"
    )
    (repo_dir / "dvc.lock").write_text(
        "schema: '2.0'\n"
        "stages:\n"
        "  app:\n"
        "    cmd: build\n"
        "    outs:\n"
        "    - path: app\n"
        "      hash: md5\n"
        f"      md5: {dir_md5}\n"
        "      size: 3\n"
        "      nfiles: 1\n"
    )
    repo.git.add(["dvc.yaml", "dvc.lock"])
    repo.git.commit(["-m", "Track app with DVC"])
    project = _make_project()
    tree = get_repo_tree_for_ref(repo, None)
    # Unpushed, the directory expands to nothing, and that must not be
    # shared under a key that a push won't change
    res = app.projects.get_ck_info_and_dvc_outs_from_tree(
        project=project, tree=tree
    )
    assert "app" not in res.dvc_lock_outs
    assert "app/index.html" not in res.dvc_lock_outs
    assert not [k for k in store.data if "ck-dvc" in k]
    # Once pushed, the same tree resolves it: no sticky miss, no stale entry
    dir_fpath = internal.make_project_path(
        project.owner_account_name,
        project.name,
        f"files/md5/{dir_md5[:2]}/{dir_md5[2:]}",
    )
    fs.objects[dir_fpath] = json_mod.dumps(
        [{"relpath": "index.html", "md5": file_md5}]
    ).encode()
    app.projects._ck_dvc_cache.clear()
    res = app.projects.get_ck_info_and_dvc_outs_from_tree(
        project=project, tree=tree
    )
    assert res.dvc_lock_outs["app"]["type"] == "dir"
    assert res.dvc_lock_outs["app/index.html"]["md5"] == file_md5
    # A complete expansion is shared, and reads back the same
    shared_keys = [k for k in store.data if "ck-dvc" in k]
    assert len(shared_keys) == 1
    app.projects._ck_dvc_cache.clear()
    res = app.projects.get_ck_info_and_dvc_outs_from_tree(
        project=project, tree=tree
    )
    assert res.dvc_lock_outs["app/index.html"]["md5"] == file_md5
    # A calkit.yaml that doesn't parse, e.g., a key wrapped over two lines,
    # leaves the files readable instead of raising
    (repo_dir / "calkit.yaml").write_text(
        "answer:\n  if a and\n    b: >-\n    Yes.\n"
    )
    repo.git.add(["calkit.yaml"])
    repo.git.commit(["-m", "Break calkit.yaml"])
    res = app.projects.get_ck_info_and_dvc_outs_from_tree(
        project=project, tree=get_repo_tree_for_ref(repo, None)
    )
    assert res.ck_info == {}
    assert res.dvc_lock_outs["app/index.html"]["md5"] == file_md5


def test_get_repo_projects_url_forms(db: Session) -> None:
    repo = f"o{uuid.uuid4().hex[:8]}/my_repo"
    forms = [
        f"https://github.com/{repo}",
        f"http://github.com/{repo}.git",
        f"https://www.github.com/{repo.upper()}",
        f"https://github.com/{repo}/",
        f"git@github.com:{repo}.git",
        f"ssh://git@github.com/{repo}",
    ]
    # Same prefix, or "_" read as a wildcard, is another repo
    others = [
        f"https://github.com/{repo}-2",
        f"https://github.com/{repo.replace('_', 'x')}",
        f"https://gitlab.com/{repo}",
    ]
    user = app.users.get_user_by_email(
        session=db, email=settings.FIRST_SUPERUSER
    )
    assert user is not None
    account = user.account
    ids = {}
    for n, url in enumerate(forms + others):
        project = Project(
            id=uuid.uuid4(),
            name=f"url-form-{repo[:9]}-{n}",
            title="url form",
            git_repo_url=url,
            owner_account_id=account.id,
            owner_account=account,
        )
        db.add(project)
        ids[url] = project.id
    db.commit()
    for url in forms:
        assert {p.id for p in app.projects.get_repo_projects(db, url)} == {
            ids[u] for u in forms
        }
