"""Save the GitHub IDs of accounts and project repos that don't have them.

Runs on each deploy, and does nothing for those that do. Anything it can't
find out is left for next time, and never stops the deploy.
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

# How long to go on starting new ones
TIME_LIMIT_SECONDS = 120


def save_repo_id(project_id: uuid.UUID) -> bool:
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
            session=session, project=project, token=token
        )


def save_account_id(account_id: uuid.UUID) -> bool:
    with Session(engine) as session:
        account = session.get(Account, account_id)
        if account is None:
            return False
        if (
            account.user is not None
            and users.get_github_id(session=session, user=account.user)
            is not None
        ):
            return account.github_id is not None
        return users.save_github_id_from_username(
            session=session, account=account
        )


def main() -> None:
    deadline = time.monotonic() + TIME_LIMIT_SECONDS
    with Session(engine) as session:
        account_ids = session.exec(
            select(Account.id).where(
                col(Account.github_id).is_(None),
                col(Account.github_name).is_not(None),
            )
        ).all()
        project_ids = session.exec(
            select(Project.id).where(col(Project.github_repo_id).is_(None))
        ).all()

    def run(job: tuple) -> str:
        save, row_id = job
        if time.monotonic() > deadline:
            return "skipped"
        try:
            return "saved" if save(row_id) else "unknown"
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
