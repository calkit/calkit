"""Suggestion todos: changes to a project by one person, like pull
requests, made in the hub's editor so far, asked for or not.

Each one's saves are commits on a branch of its own, submitted as a pull
request for whoever asked, or the project's writers, to review, or, for
someone who can edit, if they'd rather, commits straight to the default
branch. Where it goes, and whose token makes it, depends on who's making
it:

- A writer pushes to the project's repo with their own token.
- Someone granted access to suggest or edit, or sent a link that does, has
  the hub's GitHub App push to the project's repo, which needs no GitHub
  account of theirs, but runs their changes in the project's CI once
  submitted, since whoever granted it vouched for them.
- The public, if the project's open to their suggestions, suggest in a
  fork in their own GitHub account, made with their token, so the
  project's CI treats it as any outsider's pull request, without its
  secrets.

Someone with a link anyone can use needn't sign in: their suggestion is
theirs by a secret their browser keeps.
"""

import base64
import logging
import posixpath
import re
import secrets
import time
import uuid
from typing import Any, Literal
from urllib.parse import quote

import git
from fastapi import APIRouter, HTTPException
from git.exc import GitCommandError
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, func, select

from app import cache, github, mixpanel, users
from app.api.deps import CurrentUser, CurrentUserOptional, SessionDep
from app.api.routes.projects.access import (
    Access,
    get_current_link,
    get_user_access_for_path,
    used_up,
)
from app.api.routes.projects.comment_todos import (
    SourceComment,
    add_comment_to_text,
    place_on_pdf,
)
from app.api.routes.projects.core import (
    _fan_out_notifications,
    _github_token_for_repo,
    _normalize_artifact_file_path,
)
from app.api.routes.projects.todos import (
    SecretHeader,
    TodoCreated,
    TodoPublic,
    add_todo,
    can_see,
    get_creator_name,
    get_parent,
    get_project,
    get_repo_projects,
    get_todo,
    get_trailer,
    get_unlinked_owner,
    is_assignee,
    set_status,
    to_public,
)
from app.config import settings
from app.core import utcnow
from app.git import (
    _FETCHED_REF_NS,
    GIT_FETCH_TIMEOUT,
    expire_shared_read_clone,
    get_default_branch,
    get_path_at_ref,
    get_repo,
)
from app.models import Project, Todo, TodoReply, User
from app.security import hash_refresh_token

logger = logging.getLogger(__name__)

router = APIRouter()

# When each suggestion's pull request was last checked on GitHub, so pages
# listing them don't ask on every load
STATUS_TTL_SECONDS = 60
# The most text one save takes, since each is a commit in the project's repo
MAX_TEXT_LENGTH = 2_000_000
_STATUS_CHECKED: dict[uuid.UUID, float] = {}


class SuggestionPost(BaseModel):
    doc_path: str | None = Field(default=None, max_length=1024)
    title: str | None = Field(default=None, max_length=255)
    # The to-do it answers; by default, the one the request's link was sent
    # for
    parent_number: int | None = None
    # Straight to the default branch, for someone who can edit it
    direct: bool = False
    # For someone not signed in, and not sent a link of their own
    author_name: str | None = Field(default=None, max_length=255)
    author_email: EmailStr | None = None


class SuggestionState(TodoPublic):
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


class SuggestionFile(BaseModel):
    path: str = Field(max_length=1024)
    # Its text, or a comment the hub writes into it
    text: str | None = Field(default=None, max_length=MAX_TEXT_LENGTH)
    comment: SourceComment | None = None
    message: str | None = Field(default=None, max_length=1000)
    # The head the text was edited on, so others' saves aren't replaced
    base: str


class SuggestionSubmission(BaseModel):
    title: str = Field(min_length=1, max_length=255)
    # A note to whoever reviews it
    body: str | None = Field(default=None, max_length=20_000)


class SuggestionChange(BaseModel):
    path: str
    status: str
    additions: int = 0
    deletions: int = 0
    # Its diff, unless it's binary, or too large for GitHub to give
    patch: str | None = None
    # Its text as suggested, for the first few that are text
    text: str | None = None
    # Its content's hash on GitHub, which says whether it's changed since
    sha: str | None = None


class SuggestionDismissal(BaseModel):
    # In the repo, as the change it's of gives it
    path: str
    # The suggested lines to take out, from this line, numbered from 1,
    # which is where those it took out go back in, if it only took out
    new_start: int = Field(ge=1)
    new_lines: list[str]
    # What the default branch has there instead
    old_lines: list[str]
    # The file as reviewed, from its change, so one changed since isn't
    # reverted at lines that have moved
    sha: str | None = None


class SuggestionMerge(BaseModel):
    # Each changed file as reviewed, by path, from its change's ``sha``,
    # so what's merged is what was seen
    reviewed: dict[str, str | None] | None = None


# How a save says Calkit's GitHub App isn't on the suggester's account, or
# their fork, which the editor reads to offer adding it
APP_NEEDED = "Calkit app needed on"

# How many changed files' text is read for showing them as suggested
MAX_CHANGED_TEXTS = 10


def mute_mentions(text: str) -> str:
    """Text without mentions, which would notify people from what the App
    posts for someone, leaving emails as they are."""
    return re.sub(r"(?<![\w.+-])@(?=[\w-])", "@\u200b", text)


def quote_path(path: str) -> str:
    """A path in a GitHub API URL, escaped, so a name like "%2egithub" or
    "a#b" can't become another path."""
    return "/".join(quote(part, safe="") for part in path.split("/"))


def get_user_token(session: Session, user: User | None) -> str:
    if user is None:
        raise HTTPException(409, "Sign in to save")
    if not user.github_username:
        raise HTTPException(409, "GitHub account needed to save")
    try:
        return users.get_github_token(session=session, user=user)
    except HTTPException:
        raise HTTPException(409, "Reconnect GitHub to save")


def get_target(
    session: Session,
    project: Project,
    user: User | None,
    path: str | None = None,
) -> tuple[str, str, bool, Access]:
    """The token to save a suggestion with, the account it's saved in,
    whether that's a fork, and the access it's saved by, or a 409 saying
    why it can't be saved, e.g., to a path in the project.

    Access is checked on every use, so revoking it stops saving.
    """
    upstream = str(project.github_repo)
    owner = upstream.split("/")[0]
    access = get_user_access_for_path(session, project, user, path)
    if not access.allows("suggest"):
        raise HTTPException(409, access.problem or "Can't suggest here")
    if access.via == "writer":
        assert user is not None
        token = _github_token_for_repo(
            session,
            user,
            upstream,
            permissions={"contents": "write", "pull_requests": "write"},
        )
        if token is None:
            raise HTTPException(409, "Reconnect GitHub to save")
        return token, owner, False, access
    if not access.in_fork:
        return github.get_app_write_token(upstream), owner, False, access
    token = get_user_token(session, user)
    assert user is not None
    return token, str(user.github_username), True, access


def fetch_from_fork(repo: git.Repo, fork: str, branch: str, sha: str) -> None:
    """Put a fork's suggestion head in the hub's clone, so the editor can
    load it, where loading a ref looks for one fetched on demand.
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


def set_suggestion_state(
    todo: Todo, state: Literal["draft", "submitted", "merged", "closed"]
) -> None:
    """Set a suggestion's state, and its todo's with it: done once merged,
    i.e., accepted, dismissed once closed, and open again if reopened."""
    todo.suggestion_state = state
    set_status(
        todo,
        {"merged": "done", "closed": "dismissed"}.get(state, "open"),  # type: ignore[arg-type]
    )


def refresh_status(
    session: Session, project: Project, user: User | None, todo: Todo
) -> None:
    """Catch a submitted suggestion up with its pull request, merged,
    closed, or reopened on GitHub, unless checked lately.
    """
    if todo.suggestion_state not in ("submitted", "closed", "merged"):
        return
    # Its to-do, e.g., one imported merged, follows its state
    expected = {"merged": "done", "closed": "dismissed"}.get(
        str(todo.suggestion_state), "open"
    )
    if todo.status != expected:
        set_suggestion_state(todo, todo.suggestion_state)
        session.add(todo)
        session.commit()
        session.refresh(todo)
    # Closed ones too, since a pull request can be reopened
    if todo.suggestion_state == "merged" or not todo.pr_number:
        return
    now = time.monotonic()
    if now - _STATUS_CHECKED.get(todo.id, -1e9) < STATUS_TTL_SECONDS:
        return
    _STATUS_CHECKED[todo.id] = now
    upstream = str(project.github_repo)
    try:
        token = (
            _github_token_for_repo(session, user, upstream)
            if user
            else github.get_app_write_token(upstream)
        )
        if token is None:
            return
        resp = github.call_api(
            "GET", f"/repos/{upstream}/pulls/{todo.pr_number}", token
        )
    except HTTPException:
        return
    if not resp.ok:
        return
    pull = resp.json()
    state: Literal["submitted", "merged", "closed"]
    if pull.get("merged"):
        state = "merged"
    elif pull.get("state") == "closed":
        state = "closed"
    else:
        state = "submitted"
    # GitHub works out whether it merges after it's asked, so it may not
    # say yet, and what was last known stands
    mergeable = pull.get("mergeable")
    conflicts = (
        todo.pr_conflicts if mergeable is None else mergeable is False
    ) and state == "submitted"
    if state == todo.suggestion_state and conflicts == todo.pr_conflicts:
        return
    todo.pr_conflicts = conflicts
    if state != todo.suggestion_state:
        set_suggestion_state(todo, state)
    session.add(todo)
    session.commit()
    session.refresh(todo)


def close_pull_request(
    session: Session, project: Project, user: User | None, todo: Todo
) -> None:
    """Close a submitted suggestion's pull request on GitHub, and the
    suggestion with it."""

    def close(token: str | None) -> bool:
        return bool(
            token
            and todo.pr_number
            and github.call_api(
                "PATCH",
                f"/repos/{upstream}/pulls/{todo.pr_number}",
                token,
                json={"state": "closed"},
            ).ok
        )

    upstream = str(project.github_repo)
    closed = close(
        _github_token_for_repo(session, user, upstream) if user else None
    )
    # The App opened it for whoever can't close it themselves, e.g.,
    # someone not signed in withdrawing their own
    if not closed:
        try:
            closed = close(github.get_app_write_token(upstream))
        except HTTPException:
            pass
    if not closed:
        raise HTTPException(502, "Couldn't close its pull request")
    todo.suggestion_state = "closed"


def is_mine(
    session: Session, todo: Todo, user: User | None, secret: str | None
) -> bool:
    """Whether a suggestion is the user's, whoever has its secret, or, for
    one made through a personal link, whoever has the link."""
    if user is not None:
        return todo.created_by_user_id == user.id
    if (
        todo.secret_hash
        and secret
        and secrets.compare_digest(
            hash_refresh_token(secret), todo.secret_hash
        )
    ):
        return True
    link = get_current_link(session)
    return (
        link is not None
        and link.recipient_name is not None
        and todo.link_id == link.id
        and todo.secret_hash is None
    )


def get_suggestion(
    session: Session,
    project: Project,
    user: User | None,
    number: int,
    secret: str | None,
) -> Todo:
    """A suggestion of the user's, or of whoever has its secret or link."""
    todo = session.exec(
        select(Todo).where(
            Todo.project_id == project.id,
            Todo.number == number,
            Todo.kind == "suggestion",
        )
    ).first()
    if todo is None or not is_mine(session, todo, user, secret):
        raise HTTPException(404, "Suggestion not found")
    return todo


def get_state(
    session: Session,
    project: Project,
    user: User | None,
    todo: Todo,
    repo: git.Repo,
) -> tuple[SuggestionState, str | None]:
    """A suggestion as it stands on GitHub, and the token to change it
    with, if it can be.
    """
    refresh_status(session, project, user, todo)
    upstream = str(project.github_repo)
    default = get_default_branch(repo)
    try:
        out = str(repo.git.ls_remote(["origin", f"refs/heads/{default}"]))
    except GitCommandError:
        out = ""
    state = SuggestionState(
        **to_public(session, todo, user).model_dump(),
        default_branch=default,
        head_sha=out.split()[0] if out.strip() else None,
    )
    token: str | None = None
    try:
        token, account, _, access = get_target(
            session, project, user, todo.doc_path
        )
        # Where it's saved can't change, e.g., if a writer is a writer no
        # longer
        if todo.repo is not None and todo.repo.split("/")[0] != account:
            raise HTTPException(409, "Can't save here any more")
        if todo.direct and not access.allows("edit"):
            raise HTTPException(409, "Can't edit directly any more")
    except HTTPException as e:
        state.problem = str(e.detail)
    if todo.suggestion_state in ("merged", "closed"):
        state.problem = f"Suggestion {todo.suggestion_state}"
    # Straight to the default branch, which is its head
    if todo.direct:
        state.exists = True
        return state, None if state.problem else token
    if todo.repo is None or token is None or todo.branch is None:
        return state, None if state.problem else token
    ref = github.call_api(
        "GET",
        f"/repos/{todo.repo}/git/ref/heads/{quote_path(todo.branch)}",
        token,
    )
    if ref.ok:
        state.exists = True
        state.head_sha = ref.json()["object"]["sha"]
        head = f"{todo.repo.split('/')[0]}:{todo.branch}"
        compare = github.call_api(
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
                todo.suggestion_state in ("draft", "submitted")
                and commit_shas
                and len(commit_shas) == n_total
                and commit_shas != todo.commit_shas
            ):
                todo.commit_shas = commit_shas
                session.add(todo)
                session.commit()
                session.refresh(todo)
                state.n_commits = len(commit_shas)
        if todo.repo != upstream and state.head_sha:
            fetch_from_fork(repo, todo.repo, todo.branch, state.head_sha)
    return state, None if state.problem else token


def import_pull_requests(
    session: Session, project: Project, user: User
) -> None:
    """Record the project's open pull requests made elsewhere, e.g., on
    GitHub or by pushing a branch, as suggestions, so all its suggestions
    are listed together, its writers' own included.

    In a monorepo, those made outside the hub go to the project from
    ``get_unlinked_owner``, and those already tied to one project aren't
    imported into another.
    """
    upstream = project.github_repo
    if not upstream:
        return
    repo_projects = get_repo_projects(session, project)
    if get_unlinked_owner(repo_projects).id != project.id:
        return
    try:
        token = _github_token_for_repo(session, user, upstream)
        if token is None:
            return
        resp = github.call_api(
            "GET",
            f"/repos/{upstream}/pulls",
            token,
            params={"state": "open", "per_page": 100},
        )
    except HTTPException:
        return
    if not resp.ok or not isinstance(resp.json(), list):
        return
    repo_ids = [p.id for p in repo_projects]
    known = set(
        session.exec(
            select(Todo.pr_number).where(
                col(Todo.project_id).in_(repo_ids),
                col(Todo.pr_number).is_not(None),
            )
        ).all()
    )
    for pr in resp.json():
        if pr["number"] in known:
            continue
        login = (pr.get("user") or {}).get("login") or ""
        author = (
            users.get_user_by_github_username(
                session=session, github_username=login
            )
            if login
            else None
        )
        head_repo = ((pr.get("head") or {}).get("repo") or {}).get("full_name")
        # One whose fork is gone has nowhere to save to
        if not head_repo:
            continue
        number = (
            session.exec(
                select(func.max(Todo.number)).where(
                    Todo.project_id == project.id
                )
            ).one()
            or 0
        ) + 1
        session.add(
            Todo(
                project_id=project.id,
                number=number,
                kind="suggestion",
                created_by_user_id=author.id if author else None,
                guest_name=None if author else login or None,
                title=str(pr.get("title") or "")[:255] or None,
                branch=str((pr.get("head") or {}).get("ref") or "")[:255],
                repo=head_repo,
                pr_number=pr["number"],
                suggestion_state="submitted",
            )
        )
        try:
            session.commit()
        except IntegrityError:
            # Numbered by another listing at once; it's found next time
            session.rollback()


@router.post("/projects/{owner_name}/{project_name}/todos/suggestions")
def post_project_suggestion(
    owner_name: str,
    project_name: str,
    req: SuggestionPost,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> TodoCreated:
    """Start a suggestion, whose branch is made on its first save, if it
    could be saved.
    """
    project = get_project(
        owner_name, project_name, session, current_user, github=True
    )
    doc_path = (
        _normalize_artifact_file_path(req.doc_path) if req.doc_path else None
    )
    _, _, _, access = get_target(session, project, current_user, doc_path)
    if req.direct and not access.allows("edit"):
        raise HTTPException(403, "Only editors can save directly")
    link = access.link if current_user is None else None
    personal = link is not None and bool(link.recipient_name)
    guest = current_user is None and not personal
    new_secret = None
    if guest:
        if used_up(session, link, secret):
            raise HTTPException(409, "Link used up")
        new_secret = secret or secrets.token_urlsafe(32)
    parent = get_parent(session, project, req.parent_number)
    if parent is None and access.link is not None and access.link.todo_id:
        parent = session.get(Todo, access.link.todo_id)
    todo = Todo(
        project_id=project.id,
        number=0,
        kind="suggestion",
        title=req.title,
        doc_path=doc_path,
        target_kind="document" if doc_path else None,
        target_path=doc_path,
        direct=req.direct,
        suggestion_state="draft",
        # Being worked on until it's submitted
        stage="in_progress",
        parent_id=parent.id if parent else None,
        created_by_user_id=current_user.id if current_user else None,
        link_id=link.id if link is not None else None,
        # On one line, so it can't add trailers to commit messages
        guest_name=" ".join(req.author_name.split())[:255] or None
        if guest and req.author_name
        else None,
        guest_email=str(req.author_email)
        if guest and req.author_email
        else None,
        secret_hash=hash_refresh_token(new_secret) if new_secret else None,
        # Whoever asked for it reviews it, or else the project's writers
        assignee_user_id=parent.created_by_user_id if parent else None,
    )
    todo = add_todo(session, todo)
    # The ID too, since subprojects share a repo; one saving straight to the
    # default branch gets its name on its first save
    if not req.direct:
        todo.branch = f"calkit/changes/{todo.number}-{todo.id.hex[:7]}"
        session.add(todo)
        session.commit()
        session.refresh(todo)
    return TodoCreated(
        **to_public(session, todo, current_user, new_secret).model_dump(),
        # Only shown when it's new, rather than one they had
        secret=new_secret if new_secret != secret else None,
    )


@router.get("/projects/{owner_name}/{project_name}/todos/{number}/suggestion")
def get_project_suggestion(
    owner_name: str,
    project_name: str,
    number: int,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> SuggestionState:
    """A suggestion of the user's, and what the editor builds on."""
    project = get_project(
        owner_name, project_name, session, current_user, github=True
    )
    todo = get_suggestion(session, project, current_user, number, secret)
    repo = get_repo(
        project=project, user=current_user, session=session, read_only=True
    )
    return get_state(session, project, current_user, todo, repo)[0]


@router.post("/projects/{owner_name}/{project_name}/todos/{number}/files")
def post_project_suggestion_file(
    owner_name: str,
    project_name: str,
    number: int,
    req: SuggestionFile,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> SuggestionState:
    """Save a file to a suggestion, making its branch, in a fork if it goes
    in one, on its first save.
    """

    def get_fork_problem(fork: str | None) -> HTTPException | None:
        """Why the suggester's fork can't be made or written to, if it's
        that Calkit's GitHub App isn't on their account, or only on some
        of its repos, since their token reaches only what the App does."""
        login = current_user.github_username if current_user else None
        if not login:
            return None
        resp = github.call_api(
            "GET", f"/users/{login}/installation", github.create_app_token()
        )
        if resp.status_code == 404:
            return HTTPException(409, f"{APP_NEEDED} GitHub account {login}")
        if (
            fork is not None
            and resp.ok
            and resp.json().get("repository_selection") == "selected"
        ):
            return HTTPException(409, f"{APP_NEEDED} {fork}")
        return None

    project = get_project(
        owner_name, project_name, session, current_user, github=True
    )
    todo = get_suggestion(session, project, current_user, number, secret)
    path = _normalize_artifact_file_path(req.path)
    # Workflows would run in the project's CI, or the editor's fork's
    if re.match(r"^\.(git|github)(/|$)", path, re.IGNORECASE):
        raise HTTPException(400, f"Can't save to {path}")
    repo = get_repo(
        project=project, user=current_user, session=session, read_only=True
    )
    state, token = get_state(session, project, current_user, todo, repo)
    if token is None:
        raise HTTPException(409, state.problem or "Can't save")
    # As far as the access it's made by covers
    token, _, in_fork, access = get_target(
        session, project, current_user, path
    )
    if todo.direct and not access.allows("edit"):
        raise HTTPException(403, f"Only editors can save {path} directly")
    if re.search(r"[\r\n]", path):
        raise HTTPException(400, "Path can't have line breaks")
    if state.head_sha != req.base and not state.exists:
        # Nothing to pull into yet
        raise HTTPException(409, "Project changed since loading; reload")
    # A comment goes in the text as it is, wherever that's got to
    if state.head_sha != req.base and req.comment is None:
        raise HTTPException(409, "Changed since loading; pull first")
    upstream = str(project.github_repo)
    if todo.direct and not todo.branch:
        todo.branch = str(state.default_branch)
        todo.repo = upstream
    branch = str(todo.branch)
    # Only a direct one saves to the project's default branch, not, e.g.,
    # a pull request made from it
    if (
        not todo.direct
        and todo.repo == upstream
        and branch == state.default_branch
    ):
        raise HTTPException(409, "Can't save to default branch")
    if not state.exists:
        where = todo.repo
        if where is None:
            where = upstream
            if in_fork:
                resp = github.call_api(
                    "POST",
                    f"/repos/{upstream}/forks",
                    token,
                    json={"default_branch_only": True},
                )
                if not resp.ok:
                    raise get_fork_problem(None) or HTTPException(
                        502, f"Couldn't fork {upstream}: {resp.text}"
                    )
                where = str(resp.json()["full_name"])
        # A new fork takes a moment to be ready, and an old one may need
        # syncing to have the commit
        for attempt in range(10):
            resp = github.call_api(
                "POST",
                f"/repos/{where}/git/refs",
                token,
                json={"ref": f"refs/heads/{branch}", "sha": req.base},
            )
            # Already there if an earlier save got this far
            if resp.ok or (
                resp.status_code == 422 and "already exists" in resp.text
            ):
                break
            # A fork the App can't reach looks like one that's not ready
            # yet, unless the App isn't on the account at all
            denied = resp.status_code in (401, 403)
            if where != upstream and (
                denied or (resp.status_code == 404 and attempt in (0, 9))
            ):
                problem = get_fork_problem(
                    where if denied or attempt else None
                )
                if problem is not None:
                    raise problem
            if denied:
                raise HTTPException(
                    502, f"Couldn't start suggestion: {resp.text}"
                )
            if where != upstream and attempt == 2:
                github.call_api(
                    "POST",
                    f"/repos/{where}/merge-upstream",
                    token,
                    json={"branch": state.default_branch},
                )
            time.sleep(2)
        else:
            raise HTTPException(502, f"Couldn't start suggestion: {resp.text}")
        # Kept now, so a failed save below doesn't lose the branch
        todo.repo = where
        session.add(todo)
        session.commit()
        session.refresh(todo)
    where = str(todo.repo)
    in_fork = where != upstream
    # Where the project is on its branch, which may be from before it moved
    folder = get_path_at_ref(
        project, repo, state.head_sha if state.exists else req.base
    )
    repo_path = posixpath.join((folder or "").strip("/"), path).lstrip("/")
    url_path = quote_path(repo_path)
    existing = github.call_api(
        "GET",
        f"/repos/{where}/contents/{url_path}",
        token,
        params={"ref": branch},
    )
    text = req.text
    author = get_creator_name(todo)
    if req.comment is not None:
        if not (existing.ok and existing.json().get("encoding") == "base64"):
            raise HTTPException(409, f"Comments can't go in {path}")
        old = base64.b64decode(existing.json()["content"]).decode()
        comment = req.comment
        if comment.pdf_path and comment.pdf_highlight:
            comment = place_on_pdf(
                session,
                owner_name,
                project_name,
                current_user,
                path,
                old,
                comment,
            )
        text = add_comment_to_text(path, old, comment, author)
    if text is None:
        raise HTTPException(400, "Text needed")
    message = req.message or f"Edit {path}"
    # On one line when the App commits it for someone, so it can't add
    # trailers, e.g., crediting anyone
    if not in_fork and not project.current_user_can_write:
        message = (
            mute_mentions(" ".join(message.split())[:200]) or f"Edit {path}"
        )
    body: dict[str, Any] = {
        "content": base64.b64encode(text.encode()).decode(),
        "branch": branch,
    }
    # The App commits on the editor's behalf; in a fork it's them already.
    # GitHub credits a commit to whoever has its email, so it's only an
    # author's if it's theirs for sure, and otherwise in a trailer. Their
    # GitHub no-reply address comes first, since the email they signed in
    # with may be private there.
    author_email: str | None = None
    if current_user and current_user.github_username:
        author_email = (
            f"{current_user.github_username}@users.noreply.github.com"
        )
    elif current_user and current_user.email_verified:
        author_email = current_user.email
    if not in_fork and author_email and current_user:
        body["author"] = {
            "name": current_user.full_name or current_user.account.name,
            "email": author_email,
        }
    elif not in_fork:
        message = f"{message}\n\n{get_trailer(todo)}"
    body["message"] = message
    if existing.ok and isinstance(existing.json(), dict):
        body["sha"] = existing.json()["sha"]
    resp = github.call_api(
        "PUT", f"/repos/{where}/contents/{url_path}", token, json=body
    )
    if resp.status_code == 409:
        raise HTTPException(409, "Changed since loading; pull first")
    if not resp.ok:
        raise HTTPException(502, f"Couldn't save {path}: {resp.text}")
    commit_sha = str(resp.json()["commit"]["sha"])
    if not in_fork:
        expire_shared_read_clone(project, branch, head=commit_sha)
    todo.commit_shas = [*todo.commit_shas, commit_sha]
    todo.updated = utcnow()
    session.add(todo)
    session.commit()
    session.refresh(todo)
    state = get_state(session, project, current_user, todo, repo)[0]
    if todo.direct:
        state.head_sha = commit_sha
    return state


@router.post("/projects/{owner_name}/{project_name}/todos/{number}/pull")
def post_project_suggestion_pull(
    owner_name: str,
    project_name: str,
    number: int,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> SuggestionState:
    """Merge the default branch into a suggestion, bringing in changes made
    there since it started.
    """
    project = get_project(
        owner_name, project_name, session, current_user, github=True
    )
    todo = get_suggestion(session, project, current_user, number, secret)
    if todo.direct:
        raise HTTPException(400, "Saved straight to default branch")
    repo = get_repo(
        project=project, user=current_user, session=session, read_only=True
    )
    state, token = get_state(session, project, current_user, todo, repo)
    if token is None or not state.exists:
        raise HTTPException(400, state.problem or "Nothing saved yet")
    where = str(todo.repo)
    branch = str(todo.branch)
    in_fork = where != project.github_repo
    # A fork's default branch is caught up first, as what's merged
    if in_fork:
        resp = github.call_api(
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
    resp = github.call_api(
        "POST",
        f"/repos/{where}/merges",
        token,
        json={
            "base": branch,
            "head": state.default_branch,
            "commit_message": f"Merge {state.default_branch} into suggestion",
        },
    )
    if resp.status_code == 409:
        raise HTTPException(
            409, f"Conflicts with {state.default_branch}; resolve on GitHub"
        )
    # Suggestions' tokens can't write workflows, which would run in CI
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
            expire_shared_read_clone(project, branch, head=commit_sha)
        todo.commit_shas = [*todo.commit_shas, commit_sha]
        todo.updated = utcnow()
        session.add(todo)
        session.commit()
        session.refresh(todo)
    return get_state(session, project, current_user, todo, repo)[0]


@router.post("/projects/{owner_name}/{project_name}/todos/{number}/submission")
def post_project_suggestion_submission(
    owner_name: str,
    project_name: str,
    number: int,
    req: SuggestionSubmission,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> SuggestionState:
    """Submit a suggestion for review as a pull request, which answers the
    todo it was asked for in, if the submitter was who it was for. Saving
    to it after updates the pull request.
    """
    project = get_project(
        owner_name, project_name, session, current_user, github=True
    )
    todo = get_suggestion(session, project, current_user, number, secret)
    if todo.direct:
        raise HTTPException(400, "Saved straight to default branch")
    repo = get_repo(
        project=project, user=current_user, session=session, read_only=True
    )
    state, token = get_state(session, project, current_user, todo, repo)
    if token is None or not state.exists:
        raise HTTPException(400, state.problem or "Nothing saved yet")
    upstream = str(project.github_repo)
    head = f"{str(todo.repo).split('/')[0]}:{todo.branch}"
    name = get_creator_name(todo)
    note = f"\n\n{req.body.strip()}" if req.body and req.body.strip() else ""
    credit, note = mute_mentions(f"Suggested by {name}"), mute_mentions(note)
    # Where it's reviewed on the hub
    link = (
        f"/{project.owner_account.name}/{project.address}"
        f"/todo?todo={todo.number}"
    )
    resp = github.call_api(
        "GET",
        f"/repos/{upstream}/pulls",
        token,
        params={"head": head, "state": "open"},
    )
    if resp.ok and resp.json():
        pr_number = int(resp.json()[0]["number"])
    else:
        resp = github.call_api(
            "POST",
            f"/repos/{upstream}/pulls",
            token,
            json={
                "title": mute_mentions(req.title),
                "head": head,
                "base": state.default_branch,
                "body": (
                    f"{credit} [on Calkit]"
                    f"({settings.frontend_host.rstrip('/')}{link}).{note}"
                ),
                "maintainer_can_modify": True,
            },
        )
        if not resp.ok:
            raise HTTPException(502, f"Couldn't submit: {resp.text}")
        pr_number = int(resp.json()["number"])
    todo.title = req.title
    todo.body = req.body or todo.body
    todo.pr_number = pr_number
    # The project's members hear of one newly submitted, to review it
    if todo.suggestion_state != "submitted":
        _fan_out_notifications(
            session=session,
            project=project,
            commenter_id=current_user.id if current_user else uuid.uuid4(),
            message=f"{name} suggested changes: {req.title}"[:500],
            link=link,
        )
    set_suggestion_state(todo, "submitted")
    todo.waiting_on = "assignee"
    # Ready for the writers to review
    todo.stage = "ready"
    todo.updated = utcnow()
    session.add(todo)
    # Whoever asked for it hears back, with the ask done, if it was theirs
    # alone, since one sent to anyone with a link may have more to come
    parent = session.get(Todo, todo.parent_id) if todo.parent_id else None
    if (
        parent is not None
        and parent.status == "open"
        and is_assignee(session, project, parent, current_user)
    ):
        session.add(
            TodoReply(
                todo_id=parent.id,
                user_id=current_user.id if current_user else None,
                link_id=todo.link_id,
                guest_name=todo.guest_name,
                body=f"Submitted suggestion #{todo.number}",
            )
        )
        if parent.assignee_user_id or parent.assignee_email:
            set_status(parent, "done")
            session.add(parent)
    session.commit()
    session.refresh(todo)
    mixpanel.user_submitted_suggestion(
        current_user,
        project,
        in_fork=todo.repo is not None,
        for_request=todo.parent_id is not None,
    )
    return get_state(session, project, current_user, todo, repo)[0]


def get_pull_files(
    upstream: str, pr_number: int, token: str
) -> list[dict[str, Any]] | None:
    """The files a pull request changes, as GitHub lists them, all of its
    pages, or None if it can't be asked."""
    files: list[dict[str, Any]] = []
    for page in range(1, 31):
        resp = github.call_api(
            "GET",
            f"/repos/{upstream}/pulls/{pr_number}/files",
            token,
            params={"per_page": 100, "page": page},
        )
        if not resp.ok or not isinstance(resp.json(), list):
            return None
        files += resp.json()
        if len(resp.json()) < 100:
            break
    return files


def get_changes(
    session: Session, project: Project, user: User | None, todo: Todo
) -> list[SuggestionChange]:
    """The files a suggestion changes, with their diffs, from its pull
    request, or its branch before it has one, and, for the first few that
    are text, the text as suggested."""
    upstream = project.github_repo
    if not upstream or todo.direct:
        return []
    own_token = (
        _github_token_for_repo(session, user, upstream) if user else None
    )
    # Asked for with the App's token, e.g., by someone not signed in,
    # they're kept until it's saved to again, or a minute, so asking over
    # and over doesn't use up what the App can ask GitHub
    key = cache.make_key(
        "suggestion-changes", str(todo.id), todo.updated.isoformat()
    )
    if own_token is None:
        kept = cache.get_json(key)
        if isinstance(kept, list):
            return [SuggestionChange(**change) for change in kept]
    token = own_token or github.get_app_write_token(upstream)
    if todo.pr_number:
        files = get_pull_files(upstream, todo.pr_number, token)
    elif todo.repo and todo.branch:
        info = github.call_api("GET", f"/repos/{upstream}", token)
        default = info.json().get("default_branch") if info.ok else None
        head = f"{todo.repo.split('/')[0]}:{todo.branch}"
        resp = github.call_api(
            "GET", f"/repos/{upstream}/compare/{default}...{head}", token
        )
        # Nothing saved yet, so no branch to compare
        if resp.status_code == 404:
            return []
        files = resp.json().get("files") if resp.ok else None
    else:
        return []
    if not isinstance(files, list):
        raise HTTPException(502, "Couldn't get its changes from GitHub")
    changes = [
        SuggestionChange(
            path=f["filename"],
            status=f.get("status") or "modified",
            additions=int(f.get("additions") or 0),
            deletions=int(f.get("deletions") or 0),
            patch=f.get("patch"),
            sha=f.get("sha"),
        )
        for f in files
    ]
    # Their text as suggested, to show a document with its changes
    where = todo.repo or upstream
    n_read = 0
    for change in changes:
        if (
            not todo.branch
            or change.patch is None
            or change.status == "removed"
            or n_read >= MAX_CHANGED_TEXTS
        ):
            continue
        n_read += 1
        resp = github.call_api(
            "GET",
            f"/repos/{where}/contents/{quote_path(change.path)}",
            token,
            params={"ref": todo.branch},
        )
        if resp.ok and resp.json().get("encoding") == "base64":
            try:
                change.text = base64.b64decode(resp.json()["content"]).decode()
            except ValueError:
                continue
    if own_token is None:
        cache.set_json(key, [c.model_dump() for c in changes], ttl=60)
    return changes


@router.get("/projects/{owner_name}/{project_name}/todos/{number}/changes")
def get_project_suggestion_changes(
    owner_name: str,
    project_name: str,
    number: int,
    session: SessionDep,
    current_user: CurrentUserOptional,
    secret: str | None = SecretHeader,
) -> list[SuggestionChange]:
    """The files a suggestion changes, with their diffs, for whoever
    reviews it, from its pull request, or its branch before it has one."""
    project = get_project(owner_name, project_name, session, current_user)
    todo = get_todo(session, project, number)
    if todo.kind != "suggestion" or not can_see(
        project, todo, current_user, secret
    ):
        raise HTTPException(404, "Suggestion not found")
    return get_changes(session, project, current_user, todo)


def revert_lines(
    text: str, new_start: int, new_lines: list[str], old_lines: list[str]
) -> str:
    """A file's text with one suggested change taken out: the lines it
    has from a line, numbered from 1, go back to what they were, which may
    be none, or lines it took out go back in before that line.

    Raises ``ValueError`` if those aren't the lines there, e.g., it changed
    since.
    """
    lines = text.split("\n")
    start = new_start - 1
    if start > len(lines) or lines[start : start + len(new_lines)] != (
        new_lines
    ):
        raise ValueError("Lines changed")
    return "\n".join(
        lines[:start] + old_lines + lines[start + len(new_lines) :]
    )


@router.post("/projects/{owner_name}/{project_name}/todos/{number}/dismissals")
def post_project_suggestion_dismissal(
    owner_name: str,
    project_name: str,
    number: int,
    req: SuggestionDismissal,
    session: SessionDep,
    current_user: CurrentUser,
) -> list[SuggestionChange]:
    """Take one change out of a submitted suggestion, for a writer
    reviewing it: its lines go back to what the default branch has, in a
    commit on the suggestion's branch, so merging it takes only the rest.
    """
    project = get_project(owner_name, project_name, session, current_user)
    if not project.current_user_can_write:
        raise HTTPException(403, "Only writers review")
    todo = get_todo(session, project, number)
    if todo.kind != "suggestion":
        raise HTTPException(404, "Suggestion not found")
    if todo.suggestion_state != "submitted" or not todo.branch or todo.direct:
        raise HTTPException(409, "Nothing submitted to review")
    upstream = str(project.github_repo)
    token = _github_token_for_repo(session, current_user, upstream)
    if token is None:
        raise HTTPException(409, "Connect GitHub to review")
    path = req.path.strip("/")
    if ".." in path.split("/"):
        raise HTTPException(400, f"Can't change {path}")
    where = todo.repo or upstream
    url = f"/repos/{where}/contents/{quote_path(path)}"
    existing = github.call_api("GET", url, token, params={"ref": todo.branch})
    if not (existing.ok and existing.json().get("encoding") == "base64"):
        raise HTTPException(409, f"Can't change {path}")
    if req.sha is not None and req.sha != existing.json()["sha"]:
        raise HTTPException(409, f"{path} changed since loading; reload")
    try:
        text = revert_lines(
            base64.b64decode(existing.json()["content"]).decode(),
            req.new_start,
            req.new_lines,
            req.old_lines,
        )
    except ValueError:
        raise HTTPException(409, "Changed since loading; reload")
    resp = github.call_api(
        "PUT",
        url,
        token,
        json={
            "message": f"Dismiss suggested change to {path}",
            "content": base64.b64encode(text.encode()).decode(),
            "branch": todo.branch,
            "sha": existing.json()["sha"],
        },
    )
    if not resp.ok:
        # E.g., a fork whose owner doesn't let maintainers edit it
        try:
            why = str(resp.json().get("message") or "")
        except ValueError:
            why = ""
        raise HTTPException(
            409, f"Couldn't change its branch: {why or resp.status_code}"
        )
    todo.commit_shas = [*todo.commit_shas, str(resp.json()["commit"]["sha"])]
    todo.updated = utcnow()
    session.add(todo)
    session.commit()
    session.refresh(todo)
    return get_changes(session, project, current_user, todo)


@router.post("/projects/{owner_name}/{project_name}/todos/{number}/merge")
def post_project_suggestion_merge(
    owner_name: str,
    project_name: str,
    number: int,
    session: SessionDep,
    current_user: CurrentUser,
    req: SuggestionMerge | None = None,
) -> TodoPublic:
    """Merge a submitted suggestion's pull request, for the project's
    writers, which makes it done, unless it's changed since it was
    reviewed."""
    project = get_project(owner_name, project_name, session, current_user)
    if not project.current_user_can_write:
        raise HTTPException(403, "Only writers merge")
    todo = get_todo(session, project, number)
    if todo.kind != "suggestion":
        raise HTTPException(404, "Suggestion not found")
    # What GitHub says now, not what it said a while ago
    _STATUS_CHECKED.pop(todo.id, None)
    refresh_status(session, project, current_user, todo)
    if todo.suggestion_state != "submitted" or not todo.pr_number:
        raise HTTPException(409, "Nothing submitted to merge")
    if todo.pr_conflicts:
        raise HTTPException(
            409, "Conflicts with default branch: resolve on GitHub"
        )
    upstream = str(project.github_repo)
    token = _github_token_for_repo(session, current_user, upstream)
    if token is None:
        raise HTTPException(409, "Connect GitHub to merge")
    path = f"/repos/{upstream}/pulls/{todo.pr_number}/merge"
    # Only the commit whose files are those reviewed, e.g., not one its
    # suggester pushed after
    pin: dict[str, str] = {}
    if req is not None and req.reviewed is not None:
        pull = github.call_api(
            "GET", f"/repos/{upstream}/pulls/{todo.pr_number}", token
        )
        files = get_pull_files(upstream, todo.pr_number, token)
        if not pull.ok or files is None:
            raise HTTPException(502, "Couldn't check it on GitHub")
        if {f["filename"]: f.get("sha") for f in files} != req.reviewed:
            raise HTTPException(409, "Changed since reviewing; reload")
        pin = {"sha": str(pull.json()["head"]["sha"])}
    resp = github.call_api("PUT", path, token, json=pin)
    # A repo may not allow merge commits
    if resp.status_code == 405:
        resp = github.call_api(
            "PUT", path, token, json=pin | {"merge_method": "squash"}
        )
    if not resp.ok:
        try:
            why = str(resp.json().get("message") or "")
        except ValueError:
            why = ""
        raise HTTPException(409, f"Couldn't merge: {why or resp.status_code}")
    set_suggestion_state(todo, "merged")
    todo.updated = utcnow()
    session.add(todo)
    session.commit()
    session.refresh(todo)
    mixpanel.user_merged_suggestion(current_user, project)
    return to_public(session, todo, current_user)
