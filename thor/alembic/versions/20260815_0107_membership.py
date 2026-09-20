"""二期批次 E · E2 客户与会员。"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0107"
down_revision: Union[str, None] = "0106"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table("customer_profiles"):
        op.create_table(
            "customer_profiles",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("contact_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("user_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("tier", sa.String(16), nullable=False,
                      server_default="bronze", index=True),
            sa.Column("points_balance", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("store_credit_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("subscribed", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("preferences", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "contact_id",
                                name="uq_customer_profiles_tenant_contact"),
        )
    if not _has_table("customer_points_ledgers"):
        op.create_table(
            "customer_points_ledgers",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("profile_id", sa.String(36), nullable=False, index=True),
            sa.Column("delta", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("balance_after", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("reason", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("ref_id", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("idempotency_key", sa.String(255), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
            sa.UniqueConstraint("tenant_id", "idempotency_key",
                                name="uq_customer_points_ledgers_tenant_idem"),
        )
    if not _has_table("customer_store_credits"):
        op.create_table(
            "customer_store_credits",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("profile_id", sa.String(36), nullable=False, index=True),
            sa.Column("amount_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("balance_after_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("reason", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("ref_id", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("idempotency_key", sa.String(255), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
            sa.UniqueConstraint("tenant_id", "idempotency_key",
                                name="uq_customer_store_credits_tenant_idem"),
        )
    if not _has_table("customer_subscriptions"):
        op.create_table(
            "customer_subscriptions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("profile_id", sa.String(36), nullable=False, index=True),
            sa.Column("product_id", sa.String(36), nullable=False, index=True),
            sa.Column("variant_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("status", sa.String(24), nullable=False,
                      server_default="active", index=True),
            sa.Column("interval", sa.String(16), nullable=False,
                      server_default="month"),
            sa.Column("quantity", sa.Integer(), nullable=False,
                      server_default="1"),
            sa.Column("next_billing_at", sa.DateTime(), nullable=True),
            sa.Column("last_billed_at", sa.DateTime(), nullable=True),
            sa.Column("cancelled_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    for name in ("customer_subscriptions", "customer_store_credits",
                 "customer_points_ledgers", "customer_profiles"):
        if inspect(bind).has_table(name):
            op.drop_table(name)
