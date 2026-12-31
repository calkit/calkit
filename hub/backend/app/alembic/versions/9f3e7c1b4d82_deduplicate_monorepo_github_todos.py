"""Deduplicate GitHub issue and pull request todos across monorepo projects

Revision ID: 9f3e7c1b4d82
Revises: 8d4f2b6a9c31
Create Date: 2026-12-24 19:00:00.000000

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "9f3e7c1b4d82"
down_revision = "8d4f2b6a9c31"
branch_labels = None
depends_on = None


def get_repo_key(table: str) -> str:
    return rf"regexp_replace(lower({table}.git_repo_url), '\.git$', '')"


def get_owner_rank(table: str) -> str:
    # The project a repo's issues and pull requests go to sorts first: the
    # one at its root, or else the oldest
    return (
        f"({table}.path IS NOT NULL), ({table}.superproject_id IS NOT NULL), "
        f"coalesce({table}.created, '-infinity'::timestamp), {table}.id"
    )


# Whether anything was done with a todo on the hub since it was made
HAS_ACTIVITY = """(
    EXISTS (SELECT 1 FROM todoreply r WHERE r.todo_id = t.id)
    OR EXISTS (SELECT 1 FROM projectaccesslink l WHERE l.todo_id = t.id)
    OR EXISTS (SELECT 1 FROM projectpartaccess a WHERE a.todo_id = t.id)
    OR EXISTS (SELECT 1 FROM todo c WHERE c.parent_id = t.id)
)"""


def remove_duplicates(number_column: str, order_by: str) -> None:
    """Keep the first todo in ``order_by`` for each number in a repo, with
    the replies to the others.
    """
    op.execute(
        sa.text(
            f"""
            CREATE TEMPORARY TABLE duplicate_todo ON COMMIT DROP AS
            SELECT id, keep_id FROM (
                SELECT
                    t.id,
                    first_value(t.id) OVER (
                        PARTITION BY {get_repo_key("p")}, t.{number_column}
                        ORDER BY {order_by}
                    ) AS keep_id
                FROM todo t
                JOIN project p ON p.id = t.project_id
                WHERE t.{number_column} IS NOT NULL
                    AND (p.superproject_id IS NULL OR p.path IS NOT NULL)
            ) ranked
            WHERE id <> keep_id
            """
        )
    )
    op.execute(
        sa.text(
            """
            UPDATE todoreply r SET todo_id = d.keep_id
            FROM duplicate_todo d WHERE r.todo_id = d.id
            """
        )
    )
    op.execute(
        sa.text("DELETE FROM todo WHERE id IN (SELECT id FROM duplicate_todo)")
    )
    op.execute(sa.text("DROP TABLE duplicate_todo"))


def upgrade() -> None:
    # A suggestion made on the hub has a 'calkit/changes/' branch, and is
    # older than any copy imported from its pull request. Commits don't tell
    # them apart, since an imported one gets them when it's opened.
    remove_duplicates(
        "pr_number",
        f"""
        CASE WHEN t.branch LIKE 'calkit/changes/%' THEN t.created END,
        (
            t.doc_path IS NULL
            AND t.target_path IS NULL
            AND t.parent_id IS NULL
            AND t.link_id IS NULL
            AND t.secret_hash IS NULL
        ),
        (NOT {HAS_ACTIVITY}),
        {get_owner_rank("p")},
        t.created,
        t.id
        """,
    )
    # Remove pull requests made outside the hub from projects they don't go
    # to, unless something was done with them, so the one they do imports them
    op.execute(
        sa.text(
            f"""
            DELETE FROM todo
            WHERE id IN (
                SELECT t.id
                FROM todo t
                JOIN project p ON p.id = t.project_id
                WHERE t.kind = 'suggestion'
                    AND t.pr_number IS NOT NULL
                    AND p.path IS NOT NULL
                    AND (
                        t.branch IS NULL
                        OR t.branch NOT LIKE 'calkit/changes/%'
                    )
                    AND t.doc_path IS NULL
                    AND t.target_path IS NULL
                    AND t.parent_id IS NULL
                    AND t.link_id IS NULL
                    AND NOT {HAS_ACTIVITY}
                    AND EXISTS (
                        SELECT 1
                        FROM project other
                        WHERE {get_repo_key("other")} = {get_repo_key("p")}
                            AND (
                                other.superproject_id IS NULL
                                OR other.path IS NOT NULL
                            )
                            AND ({get_owner_rank("other")})
                                < ({get_owner_rank("p")})
                    )
            )
            """
        )
    )
    # Keep an issue's todo on the project whose comment it was made from, or
    # else the one made on the hub: GitHub's times, which imported ones have,
    # are whole seconds
    remove_duplicates(
        "issue_number",
        f"""
        (NOT (
            EXISTS (
                SELECT 1 FROM projectcomment pc
                WHERE pc.project_id = t.project_id
                    AND rtrim(pc.external_url, '/')
                        LIKE '%/issues/' || t.issue_number::text
            )
            OR EXISTS (
                SELECT 1 FROM releasecomment rc
                JOIN release rel ON rel.id = rc.release_id
                WHERE rel.project_id = t.project_id
                    AND rtrim(rc.external_url, '/')
                        LIKE '%/issues/' || t.issue_number::text
            )
        )),
        (t.kind IS NULL),
        (date_trunc('second', t.created) = t.created),
        (NOT (
            t.assignee_user_id IS NOT NULL
            OR t.assignee_email IS NOT NULL
            OR t.due IS NOT NULL
            OR t.target_path IS NOT NULL
            OR {HAS_ACTIVITY}
        )),
        {get_owner_rank("p")},
        t.created,
        t.id
        """,
    )


def downgrade() -> None:
    # Deleted duplicate imported rows are not restored on downgrade
    pass
