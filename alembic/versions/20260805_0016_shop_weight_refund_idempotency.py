"""shop: 计重运费 + 部分退款 + webhook 事件幂等

Revision ID: 0016
Revises: 0015
Create Date: 2026-08-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0016"
down_revision: Union[str, None] = "0015"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

# (表名, 列名, 列定义)
NEW_COLUMNS = (
    ("shipping_zones", "per_kg_fee_cents",
     sa.Column("per_kg_fee_cents", sa.Integer(), nullable=False,
               server_default="0")),
    ("shipping_zones", "free_weight_g",
     sa.Column("free_weight_g", sa.Integer(), nullable=False,
               server_default="0")),
    ("orders", "refunded_cents",
     sa.Column("refunded_cents", sa.Integer(), nullable=False,
               server_default="0")),
    ("refund_requests", "amount_cents",
     sa.Column("amount_cents", sa.Integer(), nullable=False,
               server_default="0")),
)


def _existing(bind, table: str) -> set:
    insp = inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    by_table: dict = {}
    for table, column, spec in NEW_COLUMNS:
        cols = by_table.setdefault(table, _existing(bind, table))
        if cols and column not in cols:
            op.add_column(table, spec)

    if "processed_webhook_events" not in inspect(bind).get_table_names():
        op.create_table(
            "processed_webhook_events",
            sa.Column("provider", sa.String(32), nullable=False),
            sa.Column("event_id", sa.String(128), nullable=False),
            sa.Column("event_type", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.PrimaryKeyConstraint("provider", "event_id"),
        )
        op.create_index("ix_processed_webhook_events_created_at",
                        "processed_webhook_events", ["created_at"])


def downgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    if "processed_webhook_events" in insp.get_table_names():
        op.drop_index("ix_processed_webhook_events_created_at",
                      table_name="processed_webhook_events")
        op.drop_table("processed_webhook_events")
    for table, column, _ in reversed(NEW_COLUMNS):
        if column in _existing(bind, table):
            op.drop_column(table, column)
