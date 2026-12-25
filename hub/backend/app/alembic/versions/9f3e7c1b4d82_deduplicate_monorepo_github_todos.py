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

REPO_KEY = r"regexp_replace(lower(p.git_repo_url), '\.git$', '')"


def upgrade() -> None:
    # Remove duplicate GitHub PR todos across projects sharing a repo, keeping
    # the one created on the hub (or with hub activity), else the repo root's
    op.execute(
        sa.text(
            f"""
            DELETE FROM todo
            WHERE id IN (
                SELECT id FROM (
                    SELECT
                        t.id,
                        ROW_NUMBER() OVER (
                            PARTITION BY {REPO_KEY}, t.pr_number
                            ORDER BY
                                CASE
                                    WHEN t.doc_path IS NOT NULL
                                        OR t.target_path IS NOT NULL
                                        OR t.parent_id IS NOT NULL
                                        OR t.link_id IS NOT NULL
                                        OR t.secret_hash IS NOT NULL
                                        OR json_array_length(t.commit_shas) > 0
                                    THEN 0 ELSE 1
                                END,
                                CASE
                                    WHEN EXISTS (
                                        SELECT 1 FROM todoreply r
                                        WHERE r.todo_id = t.id
                                    ) OR EXISTS (
                                        SELECT 1 FROM projectaccesslink l
                                        WHERE l.todo_id = t.id
                                    ) OR EXISTS (
                                        SELECT 1 FROM projectpartaccess a
                                        WHERE a.todo_id = t.id
                                    ) OR EXISTS (
                                        SELECT 1 FROM todo c
                                        WHERE c.parent_id = t.id
                                    )
                                    THEN 0 ELSE 1
                                END,
                                CASE WHEN p.path IS NULL THEN 0 ELSE 1 END,
                                length(coalesce(p.path, '')),
                                coalesce(p.path, ''),
                                t.created,
                                t.id
                        ) AS rn
                    FROM todo t
                    JOIN project p ON p.id = t.project_id
                    WHERE t.pr_number IS NOT NULL
                        AND (p.superproject_id IS NULL OR p.path IS NOT NULL)
                ) ranked
                WHERE rn > 1
            )
            """
        )
    )
    # Remove GitHub PRs imported into a subfolder project of a multi-project
    # repo when the root hasn't imported them yet; suggestions made on the hub
    # have a 'calkit/changes/' branch and stay on their project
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
                    AND json_array_length(t.commit_shas) = 0
                    AND NOT EXISTS (
                        SELECT 1 FROM todoreply r WHERE r.todo_id = t.id
                    )
                    AND NOT EXISTS (
                        SELECT 1 FROM projectaccesslink l
                        WHERE l.todo_id = t.id
                    )
                    AND NOT EXISTS (
                        SELECT 1 FROM projectpartaccess a
                        WHERE a.todo_id = t.id
                    )
                    AND NOT EXISTS (
                        SELECT 1 FROM todo c WHERE c.parent_id = t.id
                    )
                    AND EXISTS (
                        SELECT 1
                        FROM project other
                        WHERE other.id <> p.id
                            AND (
                                other.superproject_id IS NULL
                                OR other.path IS NOT NULL
                            )
                            AND regexp_replace(
                                lower(other.git_repo_url), '\\.git$', ''
                            ) = {REPO_KEY}
                    )
            )
            """
        )
    )
    # Remove duplicate GitHub issue todos across projects sharing a repo,
    # keeping one linked to a comment on its project, a comment todo, one with
    # hub activity, or else the repo root's
    op.execute(
        sa.text(
            f"""
            DELETE FROM todo
            WHERE id IN (
                SELECT id FROM (
                    SELECT
                        t.id,
                        ROW_NUMBER() OVER (
                            PARTITION BY {REPO_KEY}, t.issue_number
                            ORDER BY
                                CASE
                                    WHEN EXISTS (
                                        SELECT 1
                                        FROM projectcomment pc
                                        WHERE pc.project_id = t.project_id
                                            AND rtrim(pc.external_url, '/')
                                                LIKE '%/issues/'
                                                || t.issue_number::text
                                    )
                                    THEN 0 ELSE 1
                                END,
                                CASE WHEN t.kind IS NOT NULL THEN 0 ELSE 1 END,
                                CASE
                                    WHEN t.assignee_user_id IS NOT NULL
                                        OR t.assignee_email IS NOT NULL
                                        OR t.due IS NOT NULL
                                        OR t.target_path IS NOT NULL
                                        OR EXISTS (
                                            SELECT 1 FROM todoreply r
                                            WHERE r.todo_id = t.id
                                        ) OR EXISTS (
                                            SELECT 1 FROM projectaccesslink l
                                            WHERE l.todo_id = t.id
                                        ) OR EXISTS (
                                            SELECT 1 FROM projectpartaccess a
                                            WHERE a.todo_id = t.id
                                        ) OR EXISTS (
                                            SELECT 1 FROM todo c
                                            WHERE c.parent_id = t.id
                                        )
                                    THEN 0 ELSE 1
                                END,
                                CASE WHEN p.path IS NULL THEN 0 ELSE 1 END,
                                length(coalesce(p.path, '')),
                                coalesce(p.path, ''),
                                t.created,
                                t.id
                        ) AS rn
                    FROM todo t
                    JOIN project p ON p.id = t.project_id
                    WHERE t.issue_number IS NOT NULL
                        AND (p.superproject_id IS NULL OR p.path IS NOT NULL)
                ) ranked
                WHERE rn > 1
            )
            """
        )
    )


def downgrade() -> None:
    # Deleted duplicate imported rows are not restored on downgrade
    pass
