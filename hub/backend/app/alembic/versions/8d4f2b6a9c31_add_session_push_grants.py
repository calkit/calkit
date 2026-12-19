"""Add session push grants

Revision ID: 8d4f2b6a9c31
Revises: 5c2e8a7d1f93
Create Date: 2026-12-19 17:00:00.000000

"""

import sqlalchemy as sa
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


def downgrade():
    for table in ("userprojectaccess", "projectinvitation"):
        op.drop_column(table, "can_push_sessions")
