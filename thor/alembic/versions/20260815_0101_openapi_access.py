"""二期批次 D · D1/D4/D5：拆分量、审计 actor、开放 API/Webhook。"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0101"
down_revision: Union[str, None] = "0100"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def _has_column(table: str, column: str) -> bool:
    bind = op.get_bind()
    if not inspect(bind).has_table(table):
        return False
    return column in {c["name"] for c in inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if _has_table("order_items") and not _has_column(
            "order_items", "allocated_qty"):
        op.add_column("order_items", sa.Column(
            "allocated_qty", sa.Integer(), nullable=False, server_default="0"))
    if _has_table("erp_audit_events") and not _has_column(
            "erp_audit_events", "actor_kind"):
        op.add_column("erp_audit_events", sa.Column(
            "actor_kind", sa.String(16), nullable=False, server_default="user"))

    if not _has_table("merchant_api_keys"):
        op.create_table(
            "merchant_api_keys",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("name", sa.String(64), nullable=False),
            sa.Column("key_hash", sa.String(64), nullable=False),
            sa.Column("key_prefix", sa.String(16), nullable=False,
                      server_default=""),
            sa.Column("secret_masked", sa.String(32), nullable=False,
                      server_default=""),
            sa.Column("scopes", sa.JSON(), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("last_used_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      index=True),
            sa.UniqueConstraint("tenant_id", "name",
                                name="uq_merchant_api_keys_tenant_name"),
        )
    if not _has_table("webhook_subscriptions"):
        op.create_table(
            "webhook_subscriptions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("url", sa.String(512), nullable=False),
            sa.Column("events", sa.JSON(), nullable=False),
            sa.Column("secret_ciphertext", sa.String(512), nullable=False,
                      server_default=""),
            sa.Column("enabled", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      index=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "url",
                                name="uq_webhook_subscriptions_tenant_url"),
        )
    if not _has_table("webhook_deliveries"):
        op.create_table(
            "webhook_deliveries",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("subscription_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("event_type", sa.String(64), nullable=False, index=True),
            sa.Column("event_id", sa.String(64), nullable=False, index=True),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="pending", index=True),
            sa.Column("attempts", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("last_error", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("next_retry_at", sa.DateTime(), nullable=True),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      index=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "event_id",
                                name="uq_webhook_deliveries_tenant_event"),
        )
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    for name in ("webhook_deliveries", "webhook_subscriptions",
                 "merchant_api_keys"):
        if inspect(bind).has_table(name):
            op.drop_table(name)
    if _has_table("erp_audit_events") and _has_column(
            "erp_audit_events", "actor_kind"):
        with op.batch_alter_table("erp_audit_events") as batch:
            batch.drop_column("actor_kind")
    if _has_table("order_items") and _has_column(
            "order_items", "allocated_qty"):
        with op.batch_alter_table("order_items") as batch:
            batch.drop_column("allocated_qty")
