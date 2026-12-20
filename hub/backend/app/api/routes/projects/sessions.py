"""Sessions: slices of work on a project, each by one person, open until
they archive it, kept as a history of what was done.

So far these are made in the hub's editor, for suggesting changes rather
than editing directly, like suggesting in a shared document, e.g., by
someone who can't write to the project, or doesn't know Git. Each session's
saves are commits on a branch of its own, submitted as a pull request for
the project's owners to review. The branch goes in a fork
of the project's repo in the editor's own GitHub account, made with their
token, so the project's CI treats it as any outsider's pull request,
without its secrets. Those who can write to the project, or whom its owner
granted it, e.g., by an invite link for sessions, have it pushed to the
project's own repo by the hub's GitHub App instead, which needs no GitHub
account of theirs, but runs their changes in the project's CI with its
secrets once submitted.
"""

import base64
import logging
import posixpath
import re
import time
import uuid
from datetime import datetime
from typing import Any, Literal
from urllib.parse import quote

import git
import requests
from fastapi import APIRouter, HTTPException
from git.exc import GitCommandError
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import selectinload
from sqlmodel import Session, col, func, select

import app.projects
from app import github, users
from app.api.deps import CurrentUser, SessionDep
from app.api.routes.projects.core import (
    _github_token_for_repo,
    _normalize_artifact_file_path,
)
from app.core import utcnow
from app.git import (
    _FETCHED_REF_NS,
    GIT_FETCH_TIMEOUT,
    expire_shared_read_clone,
    get_default_branch,
    get_repo,
)
from app.models import Project, ProjectSession, User, UserProjectAccess

logger = logging.getLogger(__name__)

router = APIRouter()

GITHUB_API = "https://api.github.com"


class SessionPublic(BaseModel):
    id: uuid.UUID
    number: int
    title: str | None = None
    doc_path: str | None = None
    direct: bool = False
    status: Literal["open", "submitted", "merged", "closed"]
    # Who it's by, by Calkit account name
    user_id: uuid.UUID
    account_name: str
    branch: str
    # The editor's fork it's in, or None when it's in the project's repo
    fork: str | None = None
    pr_number: int | None = None
    pr_url: str | None = None
    # Where it's worked on, if not the hub
    machine_id: uuid.UUID | None = None
    workspace_path: str | None = None
    n_commits: int = 0
    archived: datetime | None = None
    created: datetime
    updated: datetime


class SessionState(SessionPublic):
    # Whether its branch exists, once something's saved
    exists: bool = False
    # What the editor builds on: its head, or, before anything's saved, the
    # default branch's
    head_sha: str | None = None
    default_branch: str | None = None
    # Commits on the default branch it doesn't have
    behind: int = 0
    # Why saving isn't possible, if it isn't
    problem: str | None = None


class SessionPost(BaseModel):
    doc_path: str | None = Field(default=None, max_length=1024)
    title: str | None = Field(default=None, max_length=255)


class SessionFile(BaseModel):
    path: str
    text: str
    message: str | None = None
    # The head the text was edited on, so others' saves aren't replaced
    base: str


class SessionPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=255)
    archived: bool | None = None


class SessionSubmission(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    # A note to the project's owners
    body: str | None = None


def has_push_grant(session: Session, project: Project, user: User) -> bool:
    """Whether the user's sessions go in the project's repo: they can
    write to it, or its owner let them, which subprojects share with the
    project they're in.
    """
    if project.current_user_access in ("write", "admin", "owner"):
        return True
    return (
        session.exec(
            select(UserProjectAccess)
            .where(UserProjectAccess.user_id == user.id)
            .where(
                col(UserProjectAccess.project_id).in_(
                    {project.id, project.root.id}
                )
            )
            .where(col(UserProjectAccess.can_push_sessions).is_(True))
            # Removing a collaborator removes their grant
            .where(col(UserProjectAccess.role_id).is_not(None))
        ).first()
        is not None
    )


def _call_github(
    method: str, path: str, token: str, **kwargs: Any
) -> requests.Response:
    try:
        return requests.request(
            method,
            f"{GITHUB_API}{path}",
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
            timeout=20,
            **kwargs,
        )
    except requests.RequestException as e:
        raise HTTPException(502, f"Couldn't reach GitHub: {e}")


def _get_app_token(upstream: str) -> str:
    owner, name = upstream.split("/", 1)
    try:
        # Only what sessions need, so nothing else can be done with it
        return github.get_app_installation_token(
            owner,
            name,
            permissions={"contents": "write", "pull_requests": "write"},
        )
    except github.GitHubAppNotConfigured:
        raise HTTPException(409, "Sessions aren't set up on this hub")
    except HTTPException as e:
        if "returned 404" in str(e.detail):
            raise HTTPException(
                409, f"Calkit's GitHub App isn't installed on {upstream}"
            )
        raise HTTPException(
            409, f"Calkit's GitHub App can't write pull requests to {upstream}"
        )


def _get_upstream_token(session: Session, project: Project, user: User) -> str:
    """The token to push to the project's repo with: a writer's own, as for
    their other writes, or else the App's, for someone granted it.
    """
    upstream = str(project.github_repo)
    if project.current_user_access in ("write", "admin", "owner"):
        token = _github_token_for_repo(session, user, upstream)
        if token is None:
            raise HTTPException(409, "Reconnect GitHub to save")
        return token
    # Checked on every use, so revoking it stops their open sessions too
    if not has_push_grant(session, project, user):
        raise HTTPException(409, "Session access revoked")
    return _get_app_token(upstream)


def _get_user_token(session: Session, user: User) -> str:
    if not user.github_username:
        raise HTTPException(409, "GitHub account needed to save")
    try:
        return users.get_github_token(session=session, user=user)
    except HTTPException:
        raise HTTPException(409, "Reconnect GitHub to save")


def _get_target(
    session: Session, project: Project, user: User
) -> tuple[str, str, bool]:
    """The token to save the user's session with, the account its branch is
    in, and whether that's a fork, or a 409 saying why they can't save.
    """
    upstream = str(project.github_repo)
    if has_push_grant(session, project, user):
        token = _get_upstream_token(session, project, user)
        return token, upstream.split("/")[0], False
    return _get_user_token(session, user), str(user.github_username), True


def _fetch_from_fork(repo: git.Repo, fork: str, branch: str, sha: str) -> None:
    """Put a fork's session head in the hub's clone, so the editor can load
    it, where loading a ref looks for one fetched on demand.
    """
    try:
        repo.commit(sha)
        return
    except ValueError:
        pass
    try:
        repo.git.fetch(
            [
                f"https://github.com/{fork}.git",
                f"+refs/heads/{branch}:{_FETCHED_REF_NS}/{sha}",
            ],
            kill_after_timeout=GIT_FETCH_TIMEOUT,
        )
    except GitCommandError as e:
        logger.warning(f"Couldn't fetch {branch} from {fork}: {e}")


def _to_public(project: Project, record: ProjectSession) -> SessionPublic:
    upstream = project.github_repo
    return SessionPublic(
        id=record.id,
        number=record.number,
        title=record.title,
        doc_path=record.doc_path,
        direct=record.direct,
        status=record.status,
        user_id=record.user_id,
        account_name=record.user.account.name,
        branch=record.branch,
        fork=record.repo if record.repo != upstream else None,
        pr_number=record.pr_number,
        pr_url=(
            f"https://github.com/{upstream}/pull/{record.pr_number}"
            if record.pr_number
            else None
        ),
        machine_id=record.machine_id,
        workspace_path=record.workspace_path,
        n_commits=len(record.commit_shas),
        archived=record.archived,
        created=record.created,
        updated=record.updated,
    )


def _refresh_status(
    session: Session,
    project: Project,
    user: User,
    record: ProjectSession,
) -> None:
    """Catch a submitted session up with its pull request, merged, closed,
    or reopened on GitHub.
    """
    # Closed ones too, since a pull request can be reopened
    if record.status not in ("submitted", "closed") or not record.pr_number:
        return
    token = _github_token_for_repo(session, user, str(project.github_repo))
    if token is None:
        return
    try:
        resp = _call_github(
            "GET",
            f"/repos/{project.github_repo}/pulls/{record.pr_number}",
            token,
        )
    except HTTPException:
        return
    if not resp.ok:
        return
    pull = resp.json()
    status: Literal["submitted", "merged", "closed"]
    if pull.get("merged"):
        status = "merged"
    elif pull.get("state") == "closed":
        status = "closed"
    else:
        status = "submitted"
    if status == record.status:
        return
    record.status = status
    session.add(record)
    session.commit()
    session.refresh(record)


def _get_project(
    owner_name: str, project_name: str, session: Session, user: User
) -> Project:
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=user,
        min_access_level="read",
    )
    if not project.github_repo:
        raise HTTPException(409, "Project has no GitHub repo")
    return project


def _get_record(
    session: Session, project: Project, user: User, session_id: uuid.UUID
) -> ProjectSession:
    record = session.get(ProjectSession, session_id)
    if (
        record is None
        or record.project_id != project.id
        or record.user_id != user.id
    ):
        raise HTTPException(404, "Session not found")
    return record


def _get_state(
    session: Session,
    project: Project,
    user: User,
    record: ProjectSession,
    repo: git.Repo,
) -> tuple[SessionState, str | None]:
    """The session as it stands on GitHub, and the token to change it with,
    if it can be.
    """
    _refresh_status(session, project, user, record)
    upstream = str(project.github_repo)
    default = get_default_branch(repo)
    try:
        out = str(repo.git.ls_remote(["origin", f"refs/heads/{default}"]))
    except GitCommandError:
        out = ""
    state = SessionState(
        **_to_public(project, record).model_dump(),
        default_branch=default,
        head_sha=out.split()[0] if out.strip() else None,
    )
    token: str | None = None
    try:
        if record.repo is None:
            token = _get_target(session, project, user)[0]
        elif record.repo == upstream:
            token = _get_upstream_token(session, project, user)
        else:
            token = _get_user_token(session, user)
    except HTTPException as e:
        state.problem = str(e.detail)
    if record.status in ("merged", "closed"):
        state.problem = f"Session {record.status}"
    if record.repo is None or token is None:
        return state, None if state.problem else token
    ref = _call_github(
        "GET", f"/repos/{record.repo}/git/ref/heads/{record.branch}", token
    )
    if ref.ok:
        state.exists = True
        state.head_sha = ref.json()["object"]["sha"]
        head = f"{record.repo.split('/')[0]}:{record.branch}"
        compare = _call_github(
            "GET", f"/repos/{upstream}/compare/{default}...{head}", token
        )
        if compare.ok:
            state.behind = int(compare.json().get("behind_by") or 0)
            # The branch is the record of its commits, which can come from
            # elsewhere, e.g., a maintainer's push to its pull request, unless
            # they're all in the default branch now, or too many to list
            commit_shas = [
                str(c["sha"]) for c in compare.json().get("commits") or []
            ]
            n_total = int(compare.json().get("total_commits") or 0)
            if (
                record.status in ("open", "submitted")
                and commit_shas
                and len(commit_shas) == n_total
                and commit_shas != record.commit_shas
            ):
                record.commit_shas = commit_shas
                session.add(record)
                session.commit()
                session.refresh(record)
                state.n_commits = len(commit_shas)
        if record.repo != upstream and state.head_sha:
            _fetch_from_fork(repo, record.repo, record.branch, state.head_sha)
    return state, None if state.problem else token


@router.get("/projects/{owner_name}/{project_name}/sessions")
def get_project_sessions(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUser,
    everyone: bool = False,
    archived: bool = False,
) -> list[SessionPublic]:
    """The user's sessions on a project, or, for those who can write to it,
    everyone's, either still going or archived, latest first.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    query = select(ProjectSession).where(
        ProjectSession.project_id == project.id
    )
    if everyone:
        if project.current_user_access not in ("write", "admin", "owner"):
            raise HTTPException(403, "Only writers see everyone's sessions")
    else:
        query = query.where(ProjectSession.user_id == current_user.id)
    if archived:
        query = query.where(col(ProjectSession.archived).is_not(None))
    else:
        query = query.where(col(ProjectSession.archived).is_(None))
    records = session.exec(
        query.options(
            selectinload(ProjectSession.user).selectinload(  # type: ignore[arg-type]
                User.account  # type: ignore[arg-type]
            )
        )
        .order_by(col(ProjectSession.updated).desc())
        .limit(200)
    ).all()
    for record in records:
        _refresh_status(session, project, current_user, record)
    return [_to_public(project, r) for r in records]


@router.post("/projects/{owner_name}/{project_name}/sessions")
def post_project_session(
    owner_name: str,
    project_name: str,
    req: SessionPost,
    session: SessionDep,
    current_user: CurrentUser,
) -> SessionPublic:
    """Start a session, whose branch is made on its first save, if it could
    be saved.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    _get_target(session, project, current_user)
    # Numbered after the project's latest, trying again if another session
    # took the number first
    for attempt in range(3):
        number = (
            session.exec(
                select(func.max(ProjectSession.number)).where(
                    ProjectSession.project_id == project.id
                )
            ).one()
            or 0
        ) + 1
        record = ProjectSession(
            project_id=project.id,
            user_id=current_user.id,
            number=number,
            title=req.title,
            doc_path=req.doc_path,
            branch="",
        )
        # The ID too, since subprojects share a repo
        record.branch = f"calkit/session/{number}-{record.id.hex[:7]}"
        session.add(record)
        try:
            session.commit()
            break
        except IntegrityError:
            session.rollback()
            if attempt == 2:
                raise HTTPException(409, "Couldn't number session; try again")
    session.refresh(record)
    return _to_public(project, record)


@router.get("/projects/{owner_name}/{project_name}/sessions/{session_id}")
def get_project_session(
    owner_name: str,
    project_name: str,
    session_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUser,
) -> SessionState:
    """A session of the user's, and what the editor builds on."""
    project = _get_project(owner_name, project_name, session, current_user)
    record = _get_record(session, project, current_user, session_id)
    repo = get_repo(
        project=project, user=current_user, session=session, read_only=True
    )
    return _get_state(session, project, current_user, record, repo)[0]


@router.post(
    "/projects/{owner_name}/{project_name}/sessions/{session_id}/files"
)
def post_project_session_file(
    owner_name: str,
    project_name: str,
    session_id: uuid.UUID,
    req: SessionFile,
    session: SessionDep,
    current_user: CurrentUser,
) -> SessionState:
    """Save a file to a session, making its branch, in a fork if it goes in
    one, on its first save.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    record = _get_record(session, project, current_user, session_id)
    path = _normalize_artifact_file_path(req.path)
    # Workflows would run in the project's CI, or the editor's fork's
    if re.match(r"^\.(git|github)(/|$)", path, re.IGNORECASE):
        raise HTTPException(400, f"Can't save to {path}")
    repo = get_repo(
        project=project, user=current_user, session=session, read_only=True
    )
    state, token = _get_state(session, project, current_user, record, repo)
    if token is None:
        raise HTTPException(409, state.problem or "Can't save")
    if state.head_sha != req.base and not state.exists:
        # Nothing to pull into yet
        raise HTTPException(409, "Project changed since loading; reload")
    if state.head_sha != req.base:
        raise HTTPException(409, "Session changed since loading; pull first")
    upstream = str(project.github_repo)
    if not state.exists:
        where = record.repo
        if where is None:
            token, _, in_fork = _get_target(session, project, current_user)
            where = upstream
            if in_fork:
                resp = _call_github(
                    "POST",
                    f"/repos/{upstream}/forks",
                    token,
                    json={"default_branch_only": True},
                )
                if not resp.ok:
                    raise HTTPException(
                        502, f"Couldn't fork {upstream}: {resp.text}"
                    )
                where = str(resp.json()["full_name"])
        # A new fork takes a moment to be ready, and an old one may need
        # syncing to have the commit
        for attempt in range(10):
            resp = _call_github(
                "POST",
                f"/repos/{where}/git/refs",
                token,
                json={"ref": f"refs/heads/{record.branch}", "sha": req.base},
            )
            # Already there if an earlier save got this far
            if resp.ok or (
                resp.status_code == 422 and "already exists" in resp.text
            ):
                break
            if resp.status_code in (401, 403):
                raise HTTPException(
                    502, f"Couldn't start session: {resp.text}"
                )
            if where != upstream and attempt == 2:
                _call_github(
                    "POST",
                    f"/repos/{where}/merge-upstream",
                    token,
                    json={"branch": state.default_branch},
                )
            time.sleep(2)
        else:
            raise HTTPException(502, f"Couldn't start session: {resp.text}")
        # Kept now, so a failed save below doesn't lose the branch
        record.repo = where
        session.add(record)
        session.commit()
        session.refresh(record)
    where = str(record.repo)
    in_fork = where != upstream
    repo_path = posixpath.join((project.path or "").strip("/"), path).lstrip(
        "/"
    )
    # Escaped, so a name like "%2egithub" or "a#b" can't become another path
    url_path = "/".join(quote(part, safe="") for part in repo_path.split("/"))
    existing = _call_github(
        "GET",
        f"/repos/{where}/contents/{url_path}",
        token,
        params={"ref": record.branch},
    )
    body: dict[str, Any] = {
        "message": req.message or f"Edit {path}",
        "content": base64.b64encode(req.text.encode()).decode(),
        "branch": record.branch,
    }
    # The App commits on the editor's behalf; in a fork it's them already.
    # GitHub credits a commit to whoever has its email, so only a verified
    # one, or else it's the App's.
    if current_user.email_verified:
        author_email: str | None = current_user.email
    elif current_user.github_username:
        author_email = (
            f"{current_user.github_username}@users.noreply.github.com"
        )
    else:
        author_email = None
    if not in_fork and author_email:
        body["author"] = {
            "name": current_user.full_name or current_user.account.name,
            "email": author_email,
        }
    if existing.ok and isinstance(existing.json(), dict):
        body["sha"] = existing.json()["sha"]
    resp = _call_github(
        "PUT", f"/repos/{where}/contents/{url_path}", token, json=body
    )
    if resp.status_code == 409:
        raise HTTPException(409, "Session changed since loading; pull first")
    if not resp.ok:
        raise HTTPException(502, f"Couldn't save {path}: {resp.text}")
    commit_sha = str(resp.json()["commit"]["sha"])
    if not in_fork:
        expire_shared_read_clone(project, record.branch, head=commit_sha)
    record.commit_shas = [*record.commit_shas, commit_sha]
    record.updated = utcnow()
    session.add(record)
    session.commit()
    session.refresh(record)
    return _get_state(session, project, current_user, record, repo)[0]


@router.post(
    "/projects/{owner_name}/{project_name}/sessions/{session_id}/pull"
)
def post_project_session_pull(
    owner_name: str,
    project_name: str,
    session_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUser,
) -> SessionState:
    """Merge the default branch into a session, bringing in changes made
    there since it started.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    record = _get_record(session, project, current_user, session_id)
    repo = get_repo(
        project=project, user=current_user, session=session, read_only=True
    )
    state, token = _get_state(session, project, current_user, record, repo)
    if token is None or not state.exists:
        raise HTTPException(400, state.problem or "Nothing saved yet")
    where = str(record.repo)
    in_fork = where != project.github_repo
    # A fork's default branch is caught up first, as what's merged
    if in_fork:
        resp = _call_github(
            "POST",
            f"/repos/{where}/merge-upstream",
            token,
            json={"branch": state.default_branch},
        )
        if not resp.ok:
            raise HTTPException(
                409,
                f"Couldn't update {state.default_branch} in {where}; "
                "update it on GitHub",
            )
    resp = _call_github(
        "POST",
        f"/repos/{where}/merges",
        token,
        json={
            "base": record.branch,
            "head": state.default_branch,
            "commit_message": f"Merge {state.default_branch} into session",
        },
    )
    if resp.status_code == 409:
        raise HTTPException(
            409, f"Conflicts with {state.default_branch}; resolve on GitHub"
        )
    # Sessions' tokens can't write workflows, which would run in CI
    if resp.status_code not in (201, 204) and "workflow" in resp.text:
        raise HTTPException(
            409,
            f"{state.default_branch} changed workflows; pull on GitHub",
        )
    if resp.status_code not in (201, 204):
        raise HTTPException(502, f"Couldn't pull: {resp.text}")
    if resp.status_code == 201:
        commit_sha = str(resp.json()["sha"])
        if not in_fork:
            expire_shared_read_clone(project, record.branch, head=commit_sha)
        record.commit_shas = [*record.commit_shas, commit_sha]
        record.updated = utcnow()
        session.add(record)
        session.commit()
        session.refresh(record)
    return _get_state(session, project, current_user, record, repo)[0]


@router.post(
    "/projects/{owner_name}/{project_name}/sessions/{session_id}/submit"
)
def post_project_session_submission(
    owner_name: str,
    project_name: str,
    session_id: uuid.UUID,
    req: SessionSubmission,
    session: SessionDep,
    current_user: CurrentUser,
) -> SessionState:
    """Submit a session for review as a pull request. Saving to it after
    updates the pull request.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    record = _get_record(session, project, current_user, session_id)
    repo = get_repo(
        project=project, user=current_user, session=session, read_only=True
    )
    state, token = _get_state(session, project, current_user, record, repo)
    if token is None or not state.exists:
        raise HTTPException(400, state.problem or "Nothing saved yet")
    upstream = str(project.github_repo)
    head = f"{str(record.repo).split('/')[0]}:{record.branch}"
    name = current_user.full_name or current_user.account.name
    note = f"\n\n{req.body.strip()}" if req.body and req.body.strip() else ""
    resp = _call_github(
        "GET",
        f"/repos/{upstream}/pulls",
        token,
        params={"head": head, "state": "open"},
    )
    if resp.ok and resp.json():
        number = int(resp.json()[0]["number"])
    else:
        resp = _call_github(
            "POST",
            f"/repos/{upstream}/pulls",
            token,
            json={
                "title": req.title,
                "head": head,
                "base": state.default_branch,
                "body": f"Suggested by {name} in a Calkit session.{note}",
                "maintainer_can_modify": True,
            },
        )
        if not resp.ok:
            raise HTTPException(502, f"Couldn't submit: {resp.text}")
        number = int(resp.json()["number"])
    record.title = req.title
    record.pr_number = number
    record.status = "submitted"
    record.updated = utcnow()
    session.add(record)
    session.commit()
    session.refresh(record)
    return _get_state(session, project, current_user, record, repo)[0]


@router.patch("/projects/{owner_name}/{project_name}/sessions/{session_id}")
def patch_project_session(
    owner_name: str,
    project_name: str,
    session_id: uuid.UUID,
    req: SessionPatch,
    session: SessionDep,
    current_user: CurrentUser,
) -> SessionPublic:
    """Rename a session, or archive it once its work is done, or bring it
    back.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    record = _get_record(session, project, current_user, session_id)
    if req.title is not None:
        record.title = req.title
    if req.archived is not None:
        record.archived = utcnow() if req.archived else None
    record.updated = utcnow()
    session.add(record)
    session.commit()
    session.refresh(record)
    return _to_public(project, record)


@router.delete("/projects/{owner_name}/{project_name}/sessions/{session_id}")
def delete_project_session(
    owner_name: str,
    project_name: str,
    session_id: uuid.UUID,
    session: SessionDep,
    current_user: CurrentUser,
) -> SessionPublic:
    """Close a session that wasn't submitted, archiving it, and leaving its
    branch, if any, on GitHub.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    record = _get_record(session, project, current_user, session_id)
    if record.status != "open":
        raise HTTPException(400, "Close its pull request on GitHub instead")
    record.status = "closed"
    record.archived = record.archived or utcnow()
    record.updated = utcnow()
    session.add(record)
    session.commit()
    session.refresh(record)
    return _to_public(project, record)
