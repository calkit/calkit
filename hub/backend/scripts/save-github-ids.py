"""Save the GitHub IDs of accounts and project repos that don't have them.

Runs on each deploy, and does nothing for those that do. Anything it can't
find out is left for next time, and never stops the deploy.

The first time, when there are none, accounts whose saved GitHub sign-in has
expired are matched by username, as they were until then. After that it could
be someone else's.
"""

import logging
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import requests
from app import github, users
from app.db import engine
from app.models import Account, Project
from app.projects import save_github_repo_id
from fastapi import HTTPException
from sqlmodel import Session, col, select

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# How long to go on starting new ones, with more the first time, since some
# are only taken then
TIME_LIMIT_SECONDS = 120
FIRST_RUN_TIME_LIMIT_SECONDS = 600


def save_repo_id(
    project_id: uuid.UUID, app_token: str | None, is_first_run: bool
) -> bool:
    with Session(engine) as session:
        project = session.get(Project, project_id)
        if project is None or not project.github_repo:
            return False
        token = None
        owner_name, repo_name = project.github_repo.split("/", 1)
        try:
            token = github.get_app_installation_token(
                owner_name, repo_name, read_only=True
            )
        except (github.GitHubAppNotConfigured, HTTPException):
            if project.owner_account.user is not None:
                try:
                    token = users.get_github_token(
                        session, project.owner_account.user
                    )
                except HTTPException:
                    pass
        return save_github_repo_id(
            session=session,
            project=project,
            token=token or app_token,
            allow_moved=is_first_run,
        )


def save_account_id(
    account_id: uuid.UUID, app_token: str | None, is_first_run: bool
) -> bool:
    with Session(engine) as session:
        account = session.get(Account, account_id)
        if account is None:
            return False
        if account.user is not None:
            try:
                users.get_github_token(session, account.user)
            except HTTPException as e:
                # Rather than GitHub being down, when it may still work
                if e.status_code != 401:
                    return False
            else:
                users.get_github_id(session=session, user=account.user)
                return account.github_id is not None
        return is_first_run and users.save_github_id_from_username(
            session=session, account=account, token=app_token
        )


def get_app_token(repos: list[str]) -> str | None:
    """A token for looking up public things, since GitHub allows few lookups
    without one, from the first of some repos the app is installed on.
    """
    for repo in repos[:20]:
        owner_name, repo_name = repo.split("/", 1)
        try:
            return github.get_app_installation_token(
                owner_name, repo_name, read_only=True
            )
        except github.GitHubAppNotConfigured:
            return None
        except (HTTPException, requests.RequestException):
            continue
    return None


def main() -> None:
    with Session(engine) as session:
        is_first_run = (
            session.exec(
                select(Account.id).where(col(Account.github_id).is_not(None))
            ).first()
            is None
        )
        # Project owners first, since their projects' repos are checked
        # against theirs, and their CI runs sign in with it
        owner_ids = set(session.exec(select(Project.owner_account_id)).all())
        account_ids = sorted(
            session.exec(
                select(Account.id).where(
                    col(Account.github_id).is_(None),
                    col(Account.github_name).is_not(None),
                )
            ).all(),
            key=lambda i: i not in owner_ids,
        )
        repos = [
            p.github_repo
            for p in session.exec(select(Project)).all()
            if p.github_repo
        ]
        project_ids = session.exec(
            select(Project.id).where(col(Project.github_repo_id).is_(None))
        ).all()
    deadline = time.monotonic() + (
        FIRST_RUN_TIME_LIMIT_SECONDS if is_first_run else TIME_LIMIT_SECONDS
    )
    app_token = get_app_token(repos) if account_ids or project_ids else None

    def run(job: tuple) -> str:
        save, row_id = job
        if time.monotonic() > deadline:
            return "skipped"
        try:
            return (
                "saved" if save(row_id, app_token, is_first_run) else "unknown"
            )
        except (requests.RequestException, HTTPException) as e:
            logger.info(f"No GitHub ID for {row_id}: {e}")
            return "unknown"
        except Exception:
            logger.exception(f"Failed to save GitHub ID for {row_id}")
            return "failed"

    with ThreadPoolExecutor(8) as pool:
        for kind, save, ids in [
            ("accounts", save_account_id, account_ids),
            ("projects", save_repo_id, project_ids),
        ]:
            counts = Counter(pool.map(run, [(save, i) for i in ids]))
            logger.info(f"GitHub IDs for {kind}: {dict(counts)}")


if __name__ == "__main__":
    main()
