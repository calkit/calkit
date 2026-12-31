"""Add where projects used to be

Revision ID: a7c3e9d15b48
Revises: 4b8e2d7f1c60
Create Date: 2026-12-30 20:00:00.000000

"""

import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from alembic import op

# revision identifiers, used by Alembic.
revision = "a7c3e9d15b48"
down_revision = "4b8e2d7f1c60"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table(
        "projectformerlocation",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("superproject_id", sa.Uuid(), nullable=True),
        sa.Column(
            "subproject_name",
            sqlmodel.sql.sqltypes.AutoString(length=255),
            nullable=True,
        ),
        sa.Column(
            "path",
            sqlmodel.sql.sqltypes.AutoString(length=512),
            nullable=False,
        ),
        sa.Column(
            "commit_sha",
            sqlmodel.sql.sqltypes.AutoString(length=64),
            nullable=True,
        ),
        sa.Column("created", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(
            ["project_id"], ["project.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["superproject_id"], ["project.id"], ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in ("project_id", "superproject_id"):
        op.create_index(
            op.f(f"ix_projectformerlocation_{column}"),
            "projectformerlocation",
            [column],
        )


def downgrade():
    op.drop_table("projectformerlocation")
