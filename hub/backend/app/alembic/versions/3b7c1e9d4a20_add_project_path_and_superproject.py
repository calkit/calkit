"""Add project path and superproject

Revision ID: 3b7c1e9d4a20
Revises: fd037aba1389

"""
from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes


# revision identifiers, used by Alembic.
revision = '3b7c1e9d4a20'
down_revision = 'fd037aba1389'
branch_labels = None
depends_on = None


def upgrade():
    op.add_column(
        'project',
        sa.Column(
            'path',
            sqlmodel.sql.sqltypes.AutoString(length=512),
            nullable=True,
        ),
    )
    op.add_column(
        'project', sa.Column('superproject_id', sa.Uuid(), nullable=True)
    )
    op.create_foreign_key(
        'project_superproject_id_fkey',
        'project',
        'project',
        ['superproject_id'],
        ['id'],
        ondelete='SET NULL',
    )
    op.create_index(
        'ix_project_superproject_id', 'project', ['superproject_id']
    )
    # One project per name for an owner, since the name is in its URL, and
    # one per folder of a repo, so two requests can't both add one
    op.create_index(
        'uq_project_owner_name',
        'project',
        ['owner_account_id', 'name'],
        unique=True,
    )
    op.create_index(
        'uq_project_repo_path',
        'project',
        [
            sa.text(r"regexp_replace(lower(git_repo_url), '\.git$', '')"),
            sa.text("coalesce(path, '')"),
        ],
        unique=True,
    )


def downgrade():
    op.drop_index('uq_project_repo_path', table_name='project')
    op.drop_index('uq_project_owner_name', table_name='project')
    op.drop_index('ix_project_superproject_id', table_name='project')
    op.drop_constraint(
        'project_superproject_id_fkey', 'project', type_='foreignkey'
    )
    op.drop_column('project', 'superproject_id')
    op.drop_column('project', 'path')
