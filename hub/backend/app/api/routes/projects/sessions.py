"""Editing sessions: someone without write access to a project, e.g., a
collaborator on a public one who's never used Git, edits its documents on a
branch of their own, which the hub's GitHub App pushes to the project's
repo, with a pull request for the project's owners to review.

Everything goes through GitHub's API with the App's installation token, so
it works the same whether or not the editor has a GitHub account, and
leaves the hub's clones alone.
"""

import base64
import posixpath
import re
from typing import Any

import requests
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

import app.projects
from app import github
from app.api.deps import CurrentUser, CurrentUserOptional, SessionDep
from app.api.routes.projects.core import _normalize_artifact_file_path
from app.git import expire_shared_read_clone
from app.models import Project, User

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
    # Commits on the default branch the session doesn't have
    behind: int = 0
    pr_number: int | None = None
    pr_url: str | None = None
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


def _get_token(project: Project) -> str:
    """The App's token for the project's repo, or a 409 saying why there
    isn't one, which the editor shows.
    """
    if not project.github_repo:
        raise HTTPException(409, "Project has no GitHub repo")
    owner, repo = project.github_repo.split("/", 1)
    try:
        return github.get_app_installation_token(owner, repo)
    except github.GitHubAppNotConfigured:
        raise HTTPException(409, "Sessions aren't set up on this hub")
    except HTTPException:
        raise HTTPException(
            409,
            f"Calkit's GitHub App isn't installed on {project.github_repo}",
        )


def _get_state(
    project: Project, user: User | None, token: str
) -> EditingSession:
    repo = str(project.github_repo)
    info = _call_github("GET", f"/repos/{repo}", token)
    if not info.ok:
        raise HTTPException(502, f"Couldn't read {repo} from GitHub")
    default = info.json()["default_branch"]
    head = _call_github("GET", f"/repos/{repo}/git/ref/heads/{default}", token)
    state = EditingSession(
        default_branch=default,
        head_sha=head.json()["object"]["sha"] if head.ok else None,
    )
    if user is None:
        return state
    state.branch = get_branch_name(user)
    ref = _call_github(
        "GET", f"/repos/{repo}/git/ref/heads/{state.branch}", token
    )
    if not ref.ok:
        return state
    state.exists = True
    state.head_sha = ref.json()["object"]["sha"]
    compare = _call_github(
        "GET", f"/repos/{repo}/compare/{state.branch}...{default}", token
    )
    if compare.ok:
        state.behind = int(compare.json().get("ahead_by") or 0)
    owner = repo.split("/")[0]
    pulls = _call_github(
        "GET",
        f"/repos/{repo}/pulls",
        token,
        params={"head": f"{owner}:{state.branch}", "state": "open"},
    )
    if pulls.ok and pulls.json():
        state.pr_number = pulls.json()[0]["number"]
        state.pr_url = pulls.json()[0]["html_url"]
    return state


def _get_project(
    owner_name: str,
    project_name: str,
    session: SessionDep,
    user: User | None,
) -> Project:
    project = app.projects.get_project(
        session=session,
        owner_name=owner_name,
        project_name=project_name,
        current_user=user,
        min_access_level="read",
    )
    if project.current_user_access in ("write", "admin", "owner"):
        raise HTTPException(400, "Writers save to the default branch")
    return project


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
    project = _get_project(owner_name, project_name, session, current_user)
    try:
        token = _get_token(project)
    except HTTPException as e:
        return EditingSession(problem=str(e.detail))
    return _get_state(project, current_user, token)


@router.post("/projects/{owner_name}/{project_name}/editing-session/files")
def post_project_editing_session_file(
    owner_name: str,
    project_name: str,
    req: EditingSessionFile,
    session: SessionDep,
    current_user: CurrentUser,
) -> EditingSession:
    """Save a file to the user's session, starting it, with a pull request,
    if this is its first save.
    """
    project = _get_project(owner_name, project_name, session, current_user)
    path = _normalize_artifact_file_path(req.path)
    if path == ".git" or path.startswith(".git/"):
        raise HTTPException(400, "Can't save into .git")
    token = _get_token(project)
    state = _get_state(project, current_user, token)
    if state.head_sha != req.base:
        raise HTTPException(409, "Session changed since loading; pull first")
    repo = project.github_repo
    branch = str(state.branch)
    if not state.exists:
        resp = _call_github(
            "POST",
            f"/repos/{repo}/git/refs",
            token,
            json={"ref": f"refs/heads/{branch}", "sha": req.base},
        )
        if not resp.ok:
            raise HTTPException(502, f"Couldn't start session: {resp.text}")
    repo_path = posixpath.join((project.path or "").strip("/"), path).lstrip(
        "/"
    )
    existing = _call_github(
        "GET",
        f"/repos/{repo}/contents/{repo_path}",
        token,
        params={"ref": branch},
    )
    name = current_user.full_name or current_user.account.name
    email = current_user.email or (
        f"{current_user.github_username}@users.noreply.github.com"
    )
    body = {
        "message": req.message or f"Edit {path}",
        "content": base64.b64encode(req.text.encode()).decode(),
        "branch": branch,
        "author": {"name": name, "email": email},
    }
    if existing.ok and isinstance(existing.json(), dict):
        body["sha"] = existing.json()["sha"]
    resp = _call_github(
        "PUT", f"/repos/{repo}/contents/{repo_path}", token, json=body
    )
    if resp.status_code == 409:
        raise HTTPException(409, "Session changed since loading; pull first")
    if not resp.ok:
        raise HTTPException(502, f"Couldn't save {path}: {resp.text}")
    expire_shared_read_clone(
        project, branch, head=resp.json()["commit"]["sha"]
    )
    state = _get_state(project, current_user, token)
    if state.pr_number is None:
        resp = _call_github(
            "POST",
            f"/repos/{repo}/pulls",
            token,
            json={
                "title": f"Edits from {name}",
                "head": branch,
                "base": state.default_branch,
                "body": (
                    f"Edits {name} made in a Calkit editing session, "
                    f"starting with {path}. Merging brings them into "
                    f"{state.default_branch}."
                ),
            },
        )
        if resp.ok:
            state.pr_number = resp.json()["number"]
            state.pr_url = resp.json()["html_url"]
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
    project = _get_project(owner_name, project_name, session, current_user)
    token = _get_token(project)
    state = _get_state(project, current_user, token)
    if not state.exists:
        raise HTTPException(400, "Nothing saved to session yet")
    resp = _call_github(
        "POST",
        f"/repos/{project.github_repo}/merges",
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
    if resp.status_code == 201:
        expire_shared_read_clone(
            project, str(state.branch), head=resp.json()["sha"]
        )
    return _get_state(project, current_user, token)
