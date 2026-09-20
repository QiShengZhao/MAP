"""二期批次 D · D0 订单结构地基：拆单/合单/改址/改品/补发。"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0099"
down_revision: Union[str, None] = "0098"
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
    if _has_table("orders"):
        if not _has_column("orders", "parent_order_id"):
            op.add_column("orders", sa.Column(
                "parent_order_id", sa.String(36), nullable=False,
                server_default=""))
            op.create_index("ix_orders_parent_order_id", "orders",
                            ["parent_order_id"])
        if not _has_column("orders", "order_kind"):
            op.add_column("orders", sa.Column(
                "order_kind", sa.String(16), nullable=False,
                server_default="original"))
        if not _has_column("orders", "change_reason"):
            op.add_column("orders", sa.Column(
                "change_reason", sa.Text(), nullable=False, server_default=""))
    if _has_table("order_items"):
        if not _has_column("order_items", "original_qty"):
            op.add_column("order_items", sa.Column(
                "original_qty", sa.Integer(), nullable=True))
        if not _has_column("order_items", "original_item_id"):
            op.add_column("order_items", sa.Column(
                "original_item_id", sa.String(36), nullable=False,
                server_default=""))
        op.execute(text(
            "UPDATE order_items SET original_qty = qty "
            "WHERE original_qty IS NULL"))
    if not _has_table("order_operations"):
        op.create_table(
            "order_operations",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("order_id", sa.String(36), nullable=False, index=True),
            sa.Column("order_item_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("operation", sa.String(24), nullable=False, index=True),
            sa.Column("before_json", sa.JSON(), nullable=False),
            sa.Column("after_json", sa.JSON(), nullable=False),
            sa.Column("reason", sa.Text(), nullable=False, server_default=""),
            sa.Column("actor_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("actor_kind", sa.String(16), nullable=False,
                      server_default="user"),
            sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
        )
        op.create_index("ix_order_operations_order_created",
                        "order_operations", ["order_id", "created_at"])
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    if _has_table("order_operations"):
        op.drop_index("ix_order_operations_order_created",
                      table_name="order_operations")
        op.drop_table("order_operations")
    if _has_table("order_items"):
        with op.batch_alter_table("order_items") as batch:
            if _has_column("order_items", "original_item_id"):
                batch.drop_column("original_item_id")
            if _has_column("order_items", "original_qty"):
                batch.drop_column("original_qty")
    if _has_table("orders"):
        with op.batch_alter_table("orders") as batch:
            if _has_column("orders", "change_reason"):
                batch.drop_column("change_reason")
            if _has_column("orders", "order_kind"):
                batch.drop_column("order_kind")
            if _has_column("orders", "parent_order_id"):
                batch.drop_column("parent_order_id")
