"""Add todos, their replies, access links, and access to parts of projects,
make invite links access links, and record which link granted access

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


def get_string_type(length: int) -> sqlmodel.sql.sqltypes.AutoString:
    return sqlmodel.sql.sqltypes.AutoString(length=length)


def upgrade():
    string = get_string_type
    op.add_column(
        "project",
        sa.Column(
            "public_collab",
            sa.String(length=16),
            nullable=False,
            server_default="suggest",
        ),
    )
    # Its todo is added once the todo table exists, which refers back to it
    op.create_table(
        "projectaccesslink",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("token_hash", string(64), nullable=False),
        sa.Column("token_encrypted", string(512), nullable=True),
        sa.Column("identity", sa.String(length=16), nullable=False),
        sa.Column("recipient_name", string(255), nullable=True),
        sa.Column("recipient_email", string(320), nullable=True),
        sa.Column("role_id", sa.Integer(), nullable=True),
        sa.Column("todo_id", sa.Uuid(), nullable=True),
        sa.Column("expires", sa.DateTime(), nullable=True),
        sa.Column("max_uses", sa.Integer(), nullable=True),
        sa.Column("use_count", sa.Integer(), nullable=False),
        sa.Column("revoked", sa.Boolean(), nullable=False),
        sa.Column("created", sa.DateTime(), nullable=False),
        sa.Column("updated", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"]),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"], ["user.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_projectaccesslink_project_id"),
        "projectaccesslink",
        ["project_id"],
    )
    op.create_index(
        op.f("ix_projectaccesslink_token_hash"),
        "projectaccesslink",
        ["token_hash"],
        unique=True,
    )
    op.create_table(
        "todo",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("title", string(255), nullable=True),
        sa.Column("body", sa.Text(), nullable=True),
        sa.Column("due", sa.DateTime(), nullable=True),
        sa.Column("target_kind", string(32), nullable=True),
        sa.Column("target_path", string(1024), nullable=True),
        sa.Column("target_key", string(255), nullable=True),
        sa.Column("kind", sa.String(length=16), nullable=True),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("link_id", sa.Uuid(), nullable=True),
        sa.Column("guest_name", string(255), nullable=True),
        sa.Column("guest_email", string(320), nullable=True),
        sa.Column("secret_hash", string(64), nullable=True),
        sa.Column("assignee_user_id", sa.Uuid(), nullable=True),
        sa.Column("assignee_email", string(320), nullable=True),
        sa.Column("waiting_on", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("closed", sa.DateTime(), nullable=True),
        sa.Column("reminded", sa.DateTime(), nullable=True),
        sa.Column("doc_path", string(1024), nullable=True),
        sa.Column("path", string(1024), nullable=True),
        sa.Column("anchor", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("thread_id", string(64), nullable=True),
        sa.Column("comment_state", sa.String(length=16), nullable=True),
        sa.Column("branch", string(255), nullable=True),
        sa.Column("repo", string(255), nullable=True),
        sa.Column("pr_number", sa.Integer(), nullable=True),
        sa.Column(
            "pr_conflicts",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column("issue_number", sa.Integer(), nullable=True),
        sa.Column(
            "stage",
            sa.String(length=16),
            nullable=False,
            server_default="ready",
        ),
        sa.Column("direct", sa.Boolean(), nullable=False),
        sa.Column(
            "commit_shas", sa.JSON(), nullable=False, server_default="[]"
        ),
        sa.Column("suggestion_state", sa.String(length=16), nullable=True),
        sa.Column("created", sa.DateTime(), nullable=False),
        sa.Column("updated", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"]),
        sa.ForeignKeyConstraint(
            ["parent_id"], ["todo.id"], ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["link_id"], ["projectaccesslink.id"], ondelete="SET NULL"
        ),
        *(
            sa.ForeignKeyConstraint([column], ["user.id"], ondelete="SET NULL")
            for column in ("created_by_user_id", "assignee_user_id")
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "project_id", "number", name="uq_todo_project_number"
        ),
    )
    # Each user's lists, which the header counts on every page, too
    for column in (
        "project_id",
        "parent_id",
        "created_by_user_id",
        "assignee_user_id",
        "secret_hash",
    ):
        op.create_index(op.f(f"ix_todo_{column}"), "todo", [column])
    op.create_foreign_key(
        "projectaccesslink_todo_id_fkey",
        "projectaccesslink",
        "todo",
        ["todo_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_table(
        "todoreply",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("todo_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("link_id", sa.Uuid(), nullable=True),
        sa.Column("guest_name", string(255), nullable=True),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("issue_comment_id", sa.BigInteger(), nullable=True),
        sa.Column("created", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["todo_id"], ["todo.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["link_id"], ["projectaccesslink.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(op.f("ix_todoreply_todo_id"), "todoreply", ["todo_id"])
    op.create_table(
        "projectpartaccess",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("target_kind", sa.String(length=16), nullable=False),
        sa.Column("target_path", string(1024), nullable=True),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("trusted", sa.Boolean(), nullable=False),
        sa.Column(
            "in_fork",
            sa.Boolean(),
            server_default=sa.false(),
            nullable=False,
        ),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("link_id", sa.Uuid(), nullable=True),
        sa.Column("via_link_id", sa.Uuid(), nullable=True),
        sa.Column("todo_id", sa.Uuid(), nullable=True),
        sa.Column("granted_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("expires", sa.DateTime(), nullable=True),
        sa.Column("created", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(
            ["link_id"], ["projectaccesslink.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["via_link_id"], ["projectaccesslink.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(["todo_id"], ["todo.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["granted_by_user_id"], ["user.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in ("project_id", "user_id", "link_id", "via_link_id"):
        op.create_index(
            op.f(f"ix_projectpartaccess_{column}"),
            "projectpartaccess",
            [column],
        )
    op.add_column(
        "userprojectaccess", sa.Column("link_id", sa.Uuid(), nullable=True)
    )
    op.create_foreign_key(
        "userprojectaccess_link_id_fkey",
        "userprojectaccess",
        "projectaccesslink",
        ["link_id"],
        ["id"],
        ondelete="SET NULL",
    )
    # Invite links become access links granting the same role by the same
    # token, so links already sent keep working as they did, never more
    # than write (1), which redeeming one was held to
    op.execute(
        """
        INSERT INTO projectaccesslink (
            id, project_id, created_by_user_id, token_hash, identity,
            recipient_name, recipient_email, role_id, expires, max_uses,
            use_count, revoked, created, updated
        )
        SELECT
            id, project_id, created_by_user_id, token_hash, 'account', name,
            email, LEAST(role_id, 1), expires, max_uses, use_count, revoked,
            created, created
        FROM projectinvitation
        """
    )
    op.drop_index(
        op.f("ix_projectinvitation_token_hash"), table_name="projectinvitation"
    )
    op.drop_table("projectinvitation")


def downgrade():
    string = get_string_type
    op.create_table(
        "projectinvitation",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column(
            "token_hash", sqlmodel.sql.sqltypes.AutoString(), nullable=False
        ),
        sa.Column("role_id", sa.Integer(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("created", sa.DateTime(), nullable=False),
        sa.Column("expires", sa.DateTime(), nullable=True),
        sa.Column("max_uses", sa.Integer(), nullable=True),
        sa.Column("use_count", sa.Integer(), nullable=False),
        sa.Column("revoked", sa.Boolean(), nullable=False),
        sa.Column("name", string(255), nullable=True),
        sa.Column("email", string(255), nullable=True),
        sa.ForeignKeyConstraint(
            ["project_id"], ["project.id"], ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["created_by_user_id"], ["user.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_projectinvitation_token_hash"),
        "projectinvitation",
        ["token_hash"],
        unique=True,
    )
    # Links granting a role on the whole project go back to being invites
    op.execute(
        """
        INSERT INTO projectinvitation (
            id, project_id, token_hash, role_id, created_by_user_id, created,
            expires, max_uses, use_count, revoked, name, email
        )
        SELECT
            id, project_id, token_hash, role_id, created_by_user_id, created,
            expires, max_uses, use_count, revoked, recipient_name,
            left(recipient_email, 255)
        FROM projectaccesslink
        WHERE role_id IS NOT NULL
        """
    )
    op.drop_constraint(
        "userprojectaccess_link_id_fkey",
        "userprojectaccess",
        type_="foreignkey",
    )
    op.drop_column("userprojectaccess", "link_id")
    for column in ("project_id", "user_id", "link_id", "via_link_id"):
        op.drop_index(
            op.f(f"ix_projectpartaccess_{column}"),
            table_name="projectpartaccess",
        )
    op.drop_table("projectpartaccess")
    op.drop_index(op.f("ix_todoreply_todo_id"), table_name="todoreply")
    op.drop_table("todoreply")
    op.drop_constraint(
        "projectaccesslink_todo_id_fkey",
        "projectaccesslink",
        type_="foreignkey",
    )
    for column in (
        "project_id",
        "parent_id",
        "created_by_user_id",
        "assignee_user_id",
        "secret_hash",
    ):
        op.drop_index(op.f(f"ix_todo_{column}"), table_name="todo")
    op.drop_table("todo")
    op.drop_index(
        op.f("ix_projectaccesslink_token_hash"), table_name="projectaccesslink"
    )
    op.drop_index(
        op.f("ix_projectaccesslink_project_id"), table_name="projectaccesslink"
    )
    op.drop_table("projectaccesslink")
    op.drop_column("project", "public_collab")
