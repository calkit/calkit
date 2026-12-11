"""Add scope to refresh tokens, for ones that only work at the MCP server

Revision ID: 8f4d2b6a9c31
Revises: 5c2e8a7d1f93
Create Date: 2026-12-09 12:00:00.000000

"""

import sqlalchemy as sa
import sqlmodel.sql.sqltypes
from alembic import op

# revision identifiers, used by Alembic.
revision = "8f4d2b6a9c31"
down_revision = "5c2e8a7d1f93"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        "refreshtoken",
        sa.Column(
            "scope",
            sqlmodel.sql.sqltypes.AutoString(length=64),
            nullable=True,
        ),
    )


def downgrade():
    op.drop_column("refreshtoken", "scope")
