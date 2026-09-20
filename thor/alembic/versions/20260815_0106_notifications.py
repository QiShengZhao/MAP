"""二期批次 E · E1 通知中心多通道。"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0106"
down_revision: Union[str, None] = "0105"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table("notification_providers"):
        op.create_table(
            "notification_providers",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("code", sa.String(64), nullable=False),
            sa.Column("channel", sa.String(24), nullable=False),
            sa.Column("display_name", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("enabled", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("config", sa.JSON(), nullable=False),
            sa.Column("secret_ciphertext", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("secret_masked", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "code",
                                name="uq_notification_providers_tenant_code"),
        )
    if not _has_table("notification_preferences"):
        op.create_table(
            "notification_preferences",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("user_id", sa.String(36), nullable=False, index=True),
            sa.Column("contact_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("channel", sa.String(24), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("preferences", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "user_id", "channel",
                                name="uq_notification_prefs_tenant_user_channel"),
        )
    if not _has_table("notification_messages"):
        op.create_table(
            "notification_messages",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("provider_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("channel", sa.String(24), nullable=False, index=True),
            sa.Column("recipient", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("subject", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("body", sa.Text(), nullable=False, server_default=""),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(24), nullable=False,
                      server_default="pending", index=True),
            sa.Column("attempts", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("max_attempts", sa.Integer(), nullable=False,
                      server_default="3"),
            sa.Column("idempotency_key", sa.String(255), nullable=False),
            sa.Column("last_error", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("next_retry_at", sa.DateTime(), nullable=True),
            sa.Column("sent_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "idempotency_key",
                                name="uq_notification_messages_tenant_idem"),
        )
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    for name in ("notification_messages", "notification_preferences",
                 "notification_providers"):
        if inspect(bind).has_table(name):
            op.drop_table(name)
