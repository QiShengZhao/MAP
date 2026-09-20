"""Add immutable ORDER-owned evidence for provider-confirmed refunds.

The table intentionally contains only normalized references, amounts, currency,
status, and timestamps.  It never archives raw provider JSON, card data,
addresses, or refund error text.  Existing Orders are not backfilled: a
historical counter cannot truthfully establish a provider-confirmed receipt.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from thor_platform.db import RLS_SQL


revision: str = "0186"
down_revision: Union[str, None] = "0185"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

TABLE = "payment_refund_receipts"


def _has_table() -> bool:
    return sa.inspect(op.get_bind()).has_table(TABLE)


def _indexes() -> set[str]:
    return {
        str(index["name"])
        for index in sa.inspect(op.get_bind()).get_indexes(TABLE)
        if index.get("name")
    }


def _create_table() -> None:
    op.create_table(
        TABLE,
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("provider", sa.String(32), nullable=False),
        sa.Column("provider_refund_id", sa.String(128), nullable=False),
        sa.Column("order_id", sa.String(36), nullable=False),
        sa.Column("order_no", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("payment_ref", sa.String(128), nullable=False),
        sa.Column("amount_cents", sa.Integer(), nullable=False),
        sa.Column("cumulative_refunded_cents", sa.Integer(), nullable=False),
        sa.Column("currency", sa.String(8), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("status", sa.String(32), nullable=False,
                  server_default="succeeded"),
        sa.Column("source", sa.String(32), nullable=False,
                  server_default="order_execution"),
        sa.Column("provider_verified_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("verified_webhook_event_id", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("webhook_verified_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"]),
        sa.UniqueConstraint("provider", "provider_refund_id",
                            name="uq_payment_refund_receipts_provider_refund"),
        sa.UniqueConstraint("provider", "idempotency_key",
                            name="uq_payment_refund_receipts_provider_key"),
        sa.UniqueConstraint("order_id", "cumulative_refunded_cents",
                            name="uq_payment_refund_receipts_order_position"),
        sa.CheckConstraint("amount_cents > 0",
                           name="ck_payment_refund_receipts_amount_positive"),
        sa.CheckConstraint("cumulative_refunded_cents >= amount_cents",
                           name="ck_payment_refund_receipts_cumulative_valid"),
    )


def _ensure_indexes() -> None:
    existing = _indexes()
    for name, columns in (
        ("ix_payment_refund_receipts_tenant_id", ["tenant_id"]),
        ("ix_payment_refund_receipts_order_id", ["order_id"]),
        ("ix_payment_refund_receipts_payment_ref", ["payment_ref"]),
        ("ix_payment_refund_receipts_verified_at", ["provider_verified_at"]),
        ("ix_payment_refund_receipts_verified_webhook_event_id",
         ["verified_webhook_event_id"]),
        ("ix_payment_refund_receipts_created_at", ["created_at"]),
    ):
        if name not in existing:
            op.create_index(name, TABLE, columns)


def upgrade() -> None:
    if not _has_table():
        _create_table()
    _ensure_indexes()
    if op.get_bind().dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    if _has_table():
        op.drop_table(TABLE)
