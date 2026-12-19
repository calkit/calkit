"""Add contribution sessions, and grants to push them to project repos

Revision ID: 8d4f2b6a9c31
Revises: 5c2e8a7d1f93
Create Date: 2026-12-19 17:00:00.000000

"""

import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from alembic import op

# revision identifiers, used by Alembic.
revision = "8d4f2b6a9c31"
down_revision = "5c2e8a7d1f93"
branch_labels = None
depends_on = None


def upgrade():
    for table in ("userprojectaccess", "projectinvitation"):
        op.add_column(
            table,
            sa.Column(
                "can_push_sessions",
                sa.Boolean(),
                nullable=False,
                server_default=sa.false(),
            ),
        )
    op.create_table(
        "contributionsession",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column(
            "title",
            sqlmodel.sql.sqltypes.AutoString(length=255),
            nullable=True,
        ),
        sa.Column(
            "doc_path",
            sqlmodel.sql.sqltypes.AutoString(length=1024),
            nullable=True,
        ),
        sa.Column(
            "branch",
            sqlmodel.sql.sqltypes.AutoString(length=255),
            nullable=False,
        ),
        sa.Column(
            "repo", sqlmodel.sql.sqltypes.AutoString(length=255), nullable=True
        ),
        sa.Column("pr_number", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("created", sa.DateTime(), nullable=False),
        sa.Column("updated", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_contributionsession_project_id"),
        "contributionsession",
        ["project_id"],
    )
    op.create_index(
        op.f("ix_contributionsession_user_id"),
        "contributionsession",
        ["user_id"],
    )


def downgrade():
    op.drop_index(
        op.f("ix_contributionsession_user_id"),
        table_name="contributionsession",
    )
    op.drop_index(
        op.f("ix_contributionsession_project_id"),
        table_name="contributionsession",
    )
    op.drop_table("contributionsession")
    for table in ("userprojectaccess", "projectinvitation"):
        op.drop_column(table, "can_push_sessions")
