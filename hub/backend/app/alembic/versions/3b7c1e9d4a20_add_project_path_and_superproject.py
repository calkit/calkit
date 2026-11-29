"""Add project path, superproject, and subprojects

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
    op.create_table(
        'subproject',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('project_id', sa.Uuid(), nullable=False),
        sa.Column(
            'path', sqlmodel.sql.sqltypes.AutoString(length=512), nullable=False
        ),
        sa.Column(
            'name', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=False
        ),
        sa.Column(
            'title', sqlmodel.sql.sqltypes.AutoString(length=255), nullable=True
        ),
        sa.Column(
            'description',
            sqlmodel.sql.sqltypes.AutoString(length=2048),
            nullable=True,
        ),
        sa.Column(
            'git_repo_url',
            sqlmodel.sql.sqltypes.AutoString(length=2048),
            nullable=True,
        ),
        sa.ForeignKeyConstraint(
            ['project_id'], ['project.id'], ondelete='CASCADE'
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('project_id', 'path'),
    )
    op.create_index(
        op.f('ix_subproject_project_id'),
        'subproject',
        ['project_id'],
        unique=False,
    )


def downgrade():
    op.drop_index(op.f('ix_subproject_project_id'), table_name='subproject')
    op.drop_table('subproject')
    op.drop_constraint(
        'project_superproject_id_fkey', 'project', type_='foreignkey'
    )
    op.drop_column('project', 'superproject_id')
    op.drop_column('project', 'path')
