"""oauth identities table + nullable password_hash

Revision ID: 0005
Revises: 0004
Create Date: 2026-08-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0005"
down_revision: Union[str, None] = "0004"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if "oauth_identities" not in inspect(bind).get_table_names():
        op.create_table(
            "oauth_identities",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("provider", sa.String(32), nullable=False),
            sa.Column("provider_user_id", sa.String(128), nullable=False),
            sa.Column("user_id", sa.String(36),
                      sa.ForeignKey("users.id"), nullable=False, index=True),
            sa.Column("email", sa.String(255), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.UniqueConstraint("provider", "provider_user_id"),
            sa.UniqueConstraint("provider", "user_id"),
        )
    # 社交注册用户无密码：放开 users.password_hash 的 NOT NULL
    cols = {c["name"]: c for c in inspect(bind).get_columns("users")}
    if cols.get("password_hash", {}).get("nullable") is False:
        op.alter_column("users", "password_hash", existing_type=sa.String(255),
                        nullable=True)


def downgrade() -> None:
    op.alter_column("users", "password_hash", existing_type=sa.String(255),
                    nullable=False)
    op.drop_table("oauth_identities")
