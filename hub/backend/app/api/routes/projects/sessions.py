"""Editing sessions: someone without write access to a project, e.g., a
collaborator on a public one who's never used Git, edits its documents on a
branch of their own, with a pull request for the project's owners to
review.

The branch goes in a fork of the project's repo in the editor's own GitHub
account, made with their token, so the project's CI treats it as any
outsider's pull request, without its secrets. Someone the owner granted
it, e.g., by an invite link for sessions, has the branch pushed to the
project's own repo by the hub's GitHub App instead, which needs no GitHub
account of theirs, but runs their edits in the project's CI with its
secrets.
"""

import base64
import logging
import posixpath
import re
import time
from typing import Any

import git
import requests
from fastapi import APIRouter, HTTPException
from git.exc import GitCommandError
from pydantic import BaseModel
from sqlmodel import Session, col, select

import app.projects
from app import github, users
from app.api.deps import CurrentUser, CurrentUserOptional, SessionDep
from app.api.routes.projects.core import _normalize_artifact_file_path
from app.git import (
    _FETCHED_REF_NS,
    GIT_FETCH_TIMEOUT,
    expire_shared_read_clone,
    get_default_branch,
    get_repo,
)
from app.models import Project, User, UserProjectAccess

logger = logging.getLogger(__name__)

router = APIRouter()

GITHUB_API = "https://api.github.com"


class EditingSession(BaseModel):
    # The branch it's on, named for its editor, which exists once something
    # is saved
    branch: str | None = None
    exists: bool = False
    # What the editor builds on: the session's head, or, before anything's
    # saved, the default branch's
    head_sha: str | None = None
    default_branch: str | None = None
    # The editor's fork it's in, or None when it's in the project's repo
    fork: str | None = None
    # Commits on the default branch the session doesn't have
    behind: int = 0
    pr_number: int | None = None
    pr_url: str | None = None
    # Where to open a pull request by hand, if opening one failed
    compare_url: str | None = None
    # Why saving isn't possible, if it isn't
    problem: str | None = None


class EditingSessionFile(BaseModel):
    path: str
    text: str
    message: str | None = None
    # The session head the text was edited on, so others' saves aren't
    # replaced
    base: str


def get_branch_name(user: User) -> str:
    slug = re.sub(r"[^a-z0-9-]+", "-", user.account.name.lower()).strip("-")
    return f"calkit/session/{slug or 'user'}"


def has_push_grant(session: Session, project: Project, user: User) -> bool:
    """Whether the owner let the user push sessions to the project's repo,
    which subprojects share with the project they're in.
    """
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


def _get_target(
    session: Session, project: Project, user: User
) -> tuple[str, str, bool]:
    """The token to save the user's session with, the account its branch is
    in, and whether that's a fork, or a 409 saying why they can't save.
    """
    upstream = str(project.github_repo)
    if has_push_grant(session, project, user):
        owner, repo = upstream.split("/", 1)
        try:
            return github.get_app_installation_token(owner, repo), owner, False
        except github.GitHubAppNotConfigured:
            raise HTTPException(409, "Sessions aren't set up on this hub")
        except HTTPException:
            raise HTTPException(
                409, f"Calkit's GitHub App isn't installed on {upstream}"
            )
    if not user.github_username:
        raise HTTPException(409, "GitHub account needed to save")
    try:
        token = users.get_github_token(session=session, user=user)
    except HTTPException:
        raise HTTPException(409, "Reconnect GitHub to save")
    return token, user.github_username, True


def _find_fork(upstream: str, owner: str, token: str) -> str | None:
    """The user's fork of the project's repo, if they have one by its name.

    A fork they renamed isn't found, so the session starts over in it, which
    GitHub returns when asked to fork again.
    """
    resp = _call_github(
        "GET", f"/repos/{owner}/{upstream.split('/', 1)[1]}", token
    )
    if not resp.ok:
        return None
    info = resp.json()
    parent = (info.get("parent") or {}).get("full_name", "")
    if info.get("fork") and parent.lower() == upstream.lower():
        return str(info["full_name"])
    return None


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


def _get_state(
    project: Project,
    user: User | None,
    session: Session,
    repo: git.Repo,
) -> tuple[EditingSession, str | None, str | None]:
    """The user's session, the token to change it with, and the repo its
    branch is in, if any.
    """
    default = get_default_branch(repo)
    try:
        out = str(repo.git.ls_remote(["origin", f"refs/heads/{default}"]))
    except GitCommandError:
        out = ""
    state = EditingSession(
        default_branch=default,
        head_sha=out.split()[0] if out.strip() else None,
    )
    if user is None:
        return state, None, None
    if not project.github_repo:
        state.problem = "Project has no GitHub repo"
        return state, None, None
    try:
        token, owner, in_fork = _get_target(session, project, user)
    except HTTPException as e:
        state.problem = str(e.detail)
        return state, None, None
    upstream = project.github_repo
    state.branch = get_branch_name(user)
    where: str | None = upstream
    if in_fork:
        where = state.fork = _find_fork(upstream, owner, token)
        if where is None:
            return state, token, None
    ref = _call_github(
        "GET", f"/repos/{where}/git/ref/heads/{state.branch}", token
    )
    if not ref.ok:
        return state, token, where
    state.exists = True
    state.head_sha = ref.json()["object"]["sha"]
    head = f"{owner}:{state.branch}"
    compare = _call_github(
        "GET", f"/repos/{upstream}/compare/{default}...{head}", token
    )
    if compare.ok:
        state.behind = int(compare.json().get("behind_by") or 0)
    pulls = _call_github(
        "GET",
        f"/repos/{upstream}/pulls",
        token,
        params={"head": head, "state": "open"},
    )
    if pulls.ok and pulls.json():
        state.pr_number = pulls.json()[0]["number"]
        state.pr_url = pulls.json()[0]["html_url"]
    else:
        state.compare_url = (
            f"https://github.com/{upstream}/compare/{default}...{head}"
        )
    if in_fork and where:
        _fetch_from_fork(repo, where, state.branch, state.head_sha)
    return state, token, where


def _get_project(
    owner_name: str,
    project_name: str,
    session: Session,
    user: User | None,
) -> tuple[Project, git.Repo]:
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=user,
        min_access_level="read",
    )
    if project.current_user_access in ("write", "admin", "owner"):
        raise HTTPException(400, "Writers save to the default branch")
    repo = get_repo(
        project=project, user=user, session=session, read_only=True
    )
    return project, repo


@router.get("/projects/{owner_name}/{project_name}/editing-session")
def get_project_editing_session(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUserOptional,
) -> EditingSession:
    """Where the signed-in user's edits to a project they can't write to
    go, and what the editor builds on.
    """
    project, repo = _get_project(
        owner_name, project_name, session, current_user
    )
    return _get_state(project, current_user, session, repo)[0]


@router.post("/projects/{owner_name}/{project_name}/editing-session/files")
def post_project_editing_session_file(
    owner_name: str,
    project_name: str,
    req: EditingSessionFile,
    session: SessionDep,
    current_user: CurrentUser,
) -> EditingSession:
    """Save a file to the user's session, starting it, with a fork if it
    goes in one, and a pull request, on its first save.
    """
    project, repo = _get_project(
        owner_name, project_name, session, current_user
    )
    path = _normalize_artifact_file_path(req.path)
    # Workflows would run in the project's CI, or the editor's fork's
    if re.match(r"^\.(git|github)(/|$)", path):
        raise HTTPException(400, f"Can't save to {path}")
    state, token, where = _get_state(project, current_user, session, repo)
    if state.problem or token is None:
        raise HTTPException(409, state.problem or "Can't save")
    if state.head_sha != req.base:
        raise HTTPException(409, "Session changed since loading; pull first")
    upstream = str(project.github_repo)
    branch = str(state.branch)
    in_fork = where != upstream
    if where is None:
        resp = _call_github(
            "POST",
            f"/repos/{upstream}/forks",
            token,
            json={"default_branch_only": True},
        )
        if not resp.ok:
            raise HTTPException(502, f"Couldn't fork {upstream}: {resp.text}")
        where = str(resp.json()["full_name"])
    if not state.exists:
        # A new fork takes a moment to be ready, and an old one may need
        # syncing to have the commit
        for attempt in range(10):
            resp = _call_github(
                "POST",
                f"/repos/{where}/git/refs",
                token,
                json={"ref": f"refs/heads/{branch}", "sha": req.base},
            )
            if resp.ok:
                break
            if in_fork and attempt == 2:
                _call_github(
                    "POST",
                    f"/repos/{where}/merge-upstream",
                    token,
                    json={"branch": state.default_branch},
                )
            time.sleep(2)
        else:
            raise HTTPException(502, f"Couldn't start session: {resp.text}")
    repo_path = posixpath.join((project.path or "").strip("/"), path).lstrip(
        "/"
    )
    existing = _call_github(
        "GET",
        f"/repos/{where}/contents/{repo_path}",
        token,
        params={"ref": branch},
    )
    name = current_user.full_name or current_user.account.name
    body: dict[str, Any] = {
        "message": req.message or f"Edit {path}",
        "content": base64.b64encode(req.text.encode()).decode(),
        "branch": branch,
    }
    # The App commits on the editor's behalf; in a fork it's them already
    if not in_fork:
        body["author"] = {
            "name": name,
            "email": current_user.email
            or f"{current_user.github_username}@users.noreply.github.com",
        }
    if existing.ok and isinstance(existing.json(), dict):
        body["sha"] = existing.json()["sha"]
    resp = _call_github(
        "PUT", f"/repos/{where}/contents/{repo_path}", token, json=body
    )
    if resp.status_code == 409:
        raise HTTPException(409, "Session changed since loading; pull first")
    if not resp.ok:
        raise HTTPException(502, f"Couldn't save {path}: {resp.text}")
    if not in_fork:
        expire_shared_read_clone(
            project, branch, head=resp.json()["commit"]["sha"]
        )
    state = _get_state(project, current_user, session, repo)[0]
    if state.pr_number is None:
        owner = where.split("/")[0]
        resp = _call_github(
            "POST",
            f"/repos/{upstream}/pulls",
            token,
            json={
                "title": f"Edits from {name}",
                "head": f"{owner}:{branch}",
                "base": state.default_branch,
                "body": (
                    f"Edits {name} made in a Calkit editing session, "
                    f"starting with {path}. Merging brings them into "
                    f"{state.default_branch}."
                ),
                "maintainer_can_modify": True,
            },
        )
        if resp.ok:
            state.pr_number = resp.json()["number"]
            state.pr_url = resp.json()["html_url"]
            state.compare_url = None
        else:
            # It's saved all the same, and can be opened by hand
            logger.warning(
                f"Couldn't open pull request for {owner}:{branch} on "
                f"{upstream}: {resp.status_code} {resp.text}"
            )
    return state


@router.post("/projects/{owner_name}/{project_name}/editing-session/pull")
def post_project_editing_session_pull(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    current_user: CurrentUser,
) -> EditingSession:
    """Merge the default branch into the user's session, bringing in
    changes made there since it started.
    """
    project, repo = _get_project(
        owner_name, project_name, session, current_user
    )
    state, token, where = _get_state(project, current_user, session, repo)
    if token is None or where is None or not state.exists:
        raise HTTPException(400, "Nothing saved to session yet")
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
            "base": state.branch,
            "head": state.default_branch,
            "commit_message": f"Merge {state.default_branch} into session",
        },
    )
    if resp.status_code == 409:
        raise HTTPException(
            409, f"Conflicts with {state.default_branch}; resolve on GitHub"
        )
    if resp.status_code not in (201, 204):
        raise HTTPException(502, f"Couldn't pull: {resp.text}")
    if resp.status_code == 201 and not in_fork:
        expire_shared_read_clone(
            project, str(state.branch), head=resp.json()["sha"]
        )
    return _get_state(project, current_user, session, repo)[0]
