"""Add GitHub IDs to accounts

Revision ID: 4b8e2d7f1c60
Revises: c1d7a4e80b36

"""

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision = "4b8e2d7f1c60"
down_revision = "c1d7a4e80b36"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # Filled in as each user signs in
    op.add_column(
        "account", sa.Column("github_id", sa.BigInteger(), nullable=True)
    )
    op.create_index(
        op.f("ix_account_github_id"), "account", ["github_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_account_github_id"), table_name="account")
    op.drop_column("account", "github_id")
