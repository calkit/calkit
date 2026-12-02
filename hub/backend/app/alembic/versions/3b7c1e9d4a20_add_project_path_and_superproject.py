"""Add project path, superproject, and subproject name

Revision ID: 3b7c1e9d4a20
Revises: fd037aba1389

"""

from alembic import op
import sqlalchemy as sa
import sqlmodel.sql.sqltypes


# revision identifiers, used by Alembic.
revision = "3b7c1e9d4a20"
down_revision = "fd037aba1389"
branch_labels = None
depends_on = None

REPO_KEY = r"regexp_replace(lower(git_repo_url), '\.git$', '')"


def upgrade():
    # Projects the new unique indexes would reject, listed rather than
    # removed, so a deploy stops before changing anything and they can be
    # cleaned up by hand
    conn = op.get_bind()
    duplicates = conn.execute(
        sa.text(
            "SELECT 'name ' || owner_account_id || '/' || lower(name), "
            "string_agg(id::text, ', ') FROM project "
            "GROUP BY owner_account_id, lower(name) HAVING count(*) > 1 "
            "UNION ALL "
            f"SELECT 'repo ' || {REPO_KEY}, string_agg(id::text, ', ') "
            f"FROM project GROUP BY {REPO_KEY} HAVING count(*) > 1"
        )
    ).all()
    if duplicates:
        raise RuntimeError(
            "Duplicate projects; remove them before upgrading: "
            + "; ".join(f"{key}: {ids}" for key, ids in duplicates)
        )
    op.add_column(
        "project",
        sa.Column(
            "path",
            sqlmodel.sql.sqltypes.AutoString(length=512),
            nullable=True,
        ),
    )
    op.add_column(
        "project", sa.Column("superproject_id", sa.Uuid(), nullable=True)
    )
    op.add_column(
        "project",
        sa.Column(
            "subproject_name",
            sqlmodel.sql.sqltypes.AutoString(length=255),
            nullable=True,
        ),
    )
    op.alter_column(
        "project",
        "name",
        existing_type=sqlmodel.sql.sqltypes.AutoString(length=255),
        nullable=True,
    )
    op.create_foreign_key(
        "project_superproject_id_fkey",
        "project",
        "project",
        ["superproject_id"],
        ["id"],
        ondelete="CASCADE",
    )
    op.create_index(
        "ix_project_superproject_id", "project", ["superproject_id"]
    )
    # A top-level project has a name unique to its owner, and a subproject
    # a name unique within its superproject
    op.create_check_constraint(
        "ck_project_name_or_subproject_name",
        "project",
        "(superproject_id IS NULL AND name IS NOT NULL"
        " AND subproject_name IS NULL)"
        " OR (superproject_id IS NOT NULL AND name IS NULL"
        " AND subproject_name IS NOT NULL)",
    )
    op.create_index(
        "uq_project_owner_name",
        "project",
        ["owner_account_id", sa.text("lower(name)")],
        unique=True,
    )
    op.create_index(
        "uq_project_subproject_name",
        "project",
        ["superproject_id", sa.text("lower(subproject_name)")],
        unique=True,
    )
    # One project per folder of a repo, so two requests can't both add one
    op.create_index(
        "uq_project_repo_path",
        "project",
        [sa.text(REPO_KEY), sa.text("coalesce(path, '')")],
        unique=True,
        postgresql_where=sa.text("superproject_id IS NULL OR path IS NOT NULL"),
    )
    # The project one was made from, e.g., a template, which it doesn't stay
    # part of, so deleting that one leaves it
    op.alter_column(
        "project",
        "parent_project_id",
        new_column_name="derived_from_project_id",
    )
    op.drop_constraint(
        "project_parent_project_id_fkey", "project", type_="foreignkey"
    )
    op.create_foreign_key(
        "project_derived_from_project_id_fkey",
        "project",
        "project",
        ["derived_from_project_id"],
        ["id"],
        ondelete="SET NULL",
    )


def downgrade():
    conn = op.get_bind()
    if conn.execute(
        sa.text("SELECT 1 FROM project WHERE superproject_id IS NOT NULL")
    ).first():
        raise RuntimeError(
            "Subprojects have no name of their own; delete them before "
            "downgrading"
        )
    op.drop_constraint(
        "project_derived_from_project_id_fkey", "project", type_="foreignkey"
    )
    op.alter_column(
        "project",
        "derived_from_project_id",
        new_column_name="parent_project_id",
    )
    op.create_foreign_key(
        "project_parent_project_id_fkey",
        "project",
        "project",
        ["parent_project_id"],
        ["id"],
    )
    op.drop_index("uq_project_repo_path", table_name="project")
    op.drop_index("uq_project_subproject_name", table_name="project")
    op.drop_index("uq_project_owner_name", table_name="project")
    op.drop_constraint(
        "ck_project_name_or_subproject_name", "project", type_="check"
    )
    op.drop_index("ix_project_superproject_id", table_name="project")
    op.drop_constraint(
        "project_superproject_id_fkey", "project", type_="foreignkey"
    )
    op.alter_column(
        "project",
        "name",
        existing_type=sqlmodel.sql.sqltypes.AutoString(length=255),
        nullable=False,
    )
    op.drop_column("project", "subproject_name")
    op.drop_column("project", "superproject_id")
    op.drop_column("project", "path")
