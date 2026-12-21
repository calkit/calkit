"""Add collaboration requests, and change sets and pending comments
answering them, make invite links requests, and record which request
granted access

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
    op.create_table(
        "collabrequest",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("direction", sa.String(length=16), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("token_hash", string(64), nullable=True),
        sa.Column("token_encrypted", string(512), nullable=True),
        sa.Column("action", sa.String(length=16), nullable=False),
        sa.Column("target_kind", string(32), nullable=False),
        sa.Column("target_path", string(1024), nullable=True),
        sa.Column("target_key", string(255), nullable=True),
        sa.Column("recipient_user_id", sa.Uuid(), nullable=True),
        sa.Column("recipient_email", string(320), nullable=True),
        sa.Column("recipient_name", string(255), nullable=True),
        sa.Column("identity", sa.String(length=16), nullable=False),
        sa.Column("title", string(255), nullable=True),
        sa.Column("message", sa.Text(), nullable=True),
        sa.Column("due", sa.DateTime(), nullable=True),
        sa.Column("expires", sa.DateTime(), nullable=True),
        sa.Column("max_uses", sa.Integer(), nullable=True),
        sa.Column("use_count", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("accepted", sa.DateTime(), nullable=True),
        sa.Column("accepted_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("completed", sa.DateTime(), nullable=True),
        sa.Column("completed_by_user_id", sa.Uuid(), nullable=True),
        sa.Column("completed_by_email", string(320), nullable=True),
        sa.Column("created", sa.DateTime(), nullable=False),
        sa.Column("updated", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"]),
        *(
            sa.ForeignKeyConstraint([column], ["user.id"], ondelete="SET NULL")
            for column in (
                "created_by_user_id",
                "recipient_user_id",
                "accepted_by_user_id",
                "completed_by_user_id",
            )
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        op.f("ix_collabrequest_project_id"), "collabrequest", ["project_id"]
    )
    op.create_index(
        op.f("ix_collabrequest_token_hash"),
        "collabrequest",
        ["token_hash"],
        unique=True,
    )
    # For each user's list, which the header counts on every page
    for column in (
        "created_by_user_id",
        "recipient_user_id",
        "accepted_by_user_id",
    ):
        op.create_index(
            op.f(f"ix_collabrequest_{column}"), "collabrequest", [column]
        )
    op.create_table(
        "changeset",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("author_name", string(255), nullable=True),
        sa.Column("author_email", string(320), nullable=True),
        sa.Column("secret_hash", string(64), nullable=True),
        sa.Column("request_id", sa.Uuid(), nullable=True),
        sa.Column("number", sa.Integer(), nullable=False),
        sa.Column("title", string(255), nullable=True),
        sa.Column("doc_path", string(1024), nullable=True),
        sa.Column("direct", sa.Boolean(), nullable=False),
        sa.Column("branch", string(255), nullable=False),
        sa.Column("repo", string(255), nullable=True),
        sa.Column("pr_number", sa.Integer(), nullable=True),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column(
            "commit_shas", sa.JSON(), nullable=False, server_default="[]"
        ),
        sa.Column("archived", sa.DateTime(), nullable=True),
        sa.Column("created", sa.DateTime(), nullable=False),
        sa.Column("updated", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["request_id"], ["collabrequest.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint(
            "project_id", "number", name="uq_changeset_project_number"
        ),
    )
    for column in ("project_id", "user_id", "request_id"):
        op.create_index(op.f(f"ix_changeset_{column}"), "changeset", [column])
    op.create_table(
        "pendingcomment",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("request_id", sa.Uuid(), nullable=True),
        sa.Column("user_id", sa.Uuid(), nullable=True),
        sa.Column("author_name", string(255), nullable=True),
        sa.Column("author_email", string(320), nullable=True),
        sa.Column("secret_hash", string(64), nullable=True),
        sa.Column("doc_path", string(1024), nullable=False),
        sa.Column("path", string(1024), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("anchor", sa.JSON(), nullable=False, server_default="{}"),
        sa.Column("thread_id", string(64), nullable=True),
        sa.Column("created", sa.DateTime(), nullable=False),
        sa.ForeignKeyConstraint(["project_id"], ["project.id"]),
        sa.ForeignKeyConstraint(["user_id"], ["user.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(
            ["request_id"], ["collabrequest.id"], ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    for column in ("project_id", "request_id", "secret_hash"):
        op.create_index(
            op.f(f"ix_pendingcomment_{column}"), "pendingcomment", [column]
        )
    op.add_column(
        "userprojectaccess", sa.Column("request_id", sa.Uuid(), nullable=True)
    )
    op.create_foreign_key(
        "userprojectaccess_request_id_fkey",
        "userprojectaccess",
        "collabrequest",
        ["request_id"],
        ["id"],
        ondelete="SET NULL",
    )
    # Invite links become requests to view or edit the project by the same
    # token, so links already sent keep working
    op.execute(
        """
        INSERT INTO collabrequest (
            id, project_id, direction, created_by_user_id, token_hash,
            action, target_kind, recipient_email, identity, title, expires,
            max_uses, use_count, status, created, updated
        )
        SELECT
            id, project_id, 'outbound', created_by_user_id, token_hash,
            CASE WHEN role_id >= 1 THEN 'edit' ELSE 'view' END, 'project',
            email, 'account', name, expires, max_uses, use_count,
            CASE WHEN revoked THEN 'cancelled' ELSE 'pending' END,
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
    op.drop_constraint(
        "userprojectaccess_request_id_fkey",
        "userprojectaccess",
        type_="foreignkey",
    )
    op.drop_column("userprojectaccess", "request_id")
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
    op.execute(
        """
        INSERT INTO projectinvitation (
            id, project_id, token_hash, role_id, created_by_user_id, created,
            expires, max_uses, use_count, revoked, name, email
        )
        SELECT
            id, project_id, token_hash,
            CASE WHEN action = 'edit' THEN 1 ELSE 0 END, created_by_user_id,
            created, expires, max_uses, use_count, status = 'cancelled',
            title, left(recipient_email, 255)
        FROM collabrequest
        WHERE target_kind = 'project' AND action IN ('view', 'edit')
            AND token_hash IS NOT NULL AND direction = 'outbound'
        """
    )
    for column in ("project_id", "request_id", "secret_hash"):
        op.drop_index(
            op.f(f"ix_pendingcomment_{column}"), table_name="pendingcomment"
        )
    op.drop_table("pendingcomment")
    for column in ("project_id", "user_id", "request_id"):
        op.drop_index(op.f(f"ix_changeset_{column}"), table_name="changeset")
    op.drop_table("changeset")
    for column in (
        "created_by_user_id",
        "recipient_user_id",
        "accepted_by_user_id",
    ):
        op.drop_index(
            op.f(f"ix_collabrequest_{column}"), table_name="collabrequest"
        )
    op.drop_index(
        op.f("ix_collabrequest_token_hash"), table_name="collabrequest"
    )
    op.drop_index(
        op.f("ix_collabrequest_project_id"), table_name="collabrequest"
    )
    op.drop_table("collabrequest")
