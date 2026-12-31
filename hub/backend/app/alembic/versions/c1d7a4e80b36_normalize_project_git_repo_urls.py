"""Normalize projects' GitHub repo URLs

Revision ID: c1d7a4e80b36
Revises: 9f3e7c1b4d82

"""

import logging
import re
from collections import Counter

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "c1d7a4e80b36"
down_revision = "9f3e7c1b4d82"
branch_labels = None
depends_on = None

logger = logging.getLogger("alembic.runtime.migration")

# Any form of a GitHub repo's URL, e.g., SSH, or with credentials embedded
GITHUB_REPO_URL = re.compile(
    r"(?:(?:https?|ssh|git)://(?:[^@/]+@)?(?:www\.)?github\.com(?::\d+)?/"
    r"|git@github\.com:)"
    r"([A-Za-z0-9._-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/*",
    re.IGNORECASE,
)


def upgrade() -> None:
    def get_key(project: sa.Row, url: str) -> tuple[str, str]:
        return url.lower(), project.path or ""

    # Project creation once saved the URL as it was typed
    conn = op.get_bind()
    projects = conn.execute(
        sa.text("SELECT id, git_repo_url, path, superproject_id FROM project")
    ).all()
    urls = {}
    for project in projects:
        match = GITHUB_REPO_URL.fullmatch(project.git_repo_url.strip())
        urls[project.id] = (
            f"https://github.com/{match.group(1)}/{match.group(2)}"
            if match
            else project.git_repo_url
        )
    # Those uq_project_repo_path allows one of for each folder of a repo
    unique = [
        p for p in projects if p.superproject_id is None or p.path is not None
    ]
    counts = Counter(get_key(p, urls[p.id]) for p in unique)
    unique_ids = {p.id for p in unique}
    for project in projects:
        url = urls[project.id]
        if url == project.git_repo_url:
            continue
        # Which one to keep is up to a person
        if project.id in unique_ids and counts[get_key(project, url)] > 1:
            logger.warning(
                f"Not normalizing repo URL of project {project.id}: another "
                f"is at '{project.path or 'the repo root'}' of {url}"
            )
            continue
        conn.execute(
            sa.text("UPDATE project SET git_repo_url = :url WHERE id = :id"),
            {"url": url, "id": project.id},
        )


def downgrade() -> None:
    # The forms they were saved in aren't kept
    pass
