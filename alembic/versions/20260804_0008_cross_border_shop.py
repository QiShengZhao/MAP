"""cross-border shop: products, shipping zones, orders, shipments, tracking

Revision ID: 0008
Revises: 0007
Create Date: 2026-08-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0008"
down_revision: Union[str, None] = "0007"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    existing = set(inspect(bind).get_table_names())

    if "shipping_zones" not in existing:
        op.create_table(
            "shipping_zones",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), index=True),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("countries", sa.JSON(), nullable=False),
            sa.Column("base_fee_cents", sa.Integer(), nullable=False),
            sa.Column("addl_item_fee_cents", sa.Integer(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
    if "products" not in existing:
        op.create_table(
            "products",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), index=True),
            sa.Column("name", sa.String(255), nullable=False),
            sa.Column("description", sa.Text(), nullable=False),
            sa.Column("image_url", sa.String(512), nullable=False),
            sa.Column("price_cents", sa.Integer(), nullable=False),
            sa.Column("currency", sa.String(8), nullable=False),
            sa.Column("stock", sa.Integer(), nullable=False),
            sa.Column("weight_g", sa.Integer(), nullable=False),
            sa.Column("zone_id", sa.String(36), nullable=True, index=True),
            sa.Column("active", sa.Boolean(), nullable=False),
            sa.Column("waffo_product_id", sa.String(64), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
    if "orders" not in existing:
        op.create_table(
            "orders",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), index=True),
            sa.Column("user_id", sa.String(36), index=True),
            sa.Column("order_no", sa.String(32), unique=True),
            sa.Column("status", sa.String(32), nullable=False, index=True),
            sa.Column("currency", sa.String(8), nullable=False),
            sa.Column("subtotal_cents", sa.Integer(), nullable=False),
            sa.Column("shipping_fee_cents", sa.Integer(), nullable=False),
            sa.Column("total_cents", sa.Integer(), nullable=False),
            sa.Column("address", sa.JSON(), nullable=False),
            sa.Column("waffo_session_id", sa.String(64), nullable=False),
            sa.Column("waffo_order_id", sa.String(64), nullable=False),
            sa.Column("paid_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
    if "order_items" not in existing:
        op.create_table(
            "order_items",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), index=True),
            sa.Column("order_id", sa.String(36),
                      sa.ForeignKey("orders.id"), index=True),
            sa.Column("product_id", sa.String(36), index=True),
            sa.Column("product_name", sa.String(255), nullable=False),
            sa.Column("unit_price_cents", sa.Integer(), nullable=False),
            sa.Column("qty", sa.Integer(), nullable=False),
        )
    if "shipments" not in existing:
        op.create_table(
            "shipments",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), index=True),
            sa.Column("order_id", sa.String(36),
                      sa.ForeignKey("orders.id"), unique=True),
            sa.Column("carrier", sa.String(64), nullable=False),
            sa.Column("tracking_no", sa.String(128), nullable=False, index=True),
            sa.Column("track17_num", sa.String(64), nullable=False),
            sa.Column("track17_registered", sa.Boolean(), nullable=False),
            sa.Column("status", sa.String(32), nullable=False, index=True),
            sa.Column("shipped_at", sa.DateTime(), nullable=False),
            sa.Column("delivered_at", sa.DateTime(), nullable=True),
        )
    if "tracking_events" not in existing:
        op.create_table(
            "tracking_events",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), index=True),
            sa.Column("shipment_id", sa.String(36),
                      sa.ForeignKey("shipments.id"), index=True),
            sa.Column("occurred_at", sa.DateTime(), nullable=True),
            sa.Column("location", sa.String(255), nullable=False),
            sa.Column("description", sa.Text(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )


def downgrade() -> None:
    for t in ("tracking_events", "shipments", "order_items",
              "orders", "products", "shipping_zones"):
        op.drop_table(t)
