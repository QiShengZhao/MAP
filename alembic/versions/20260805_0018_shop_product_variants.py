"""shop: 商品规格 SKU（库存与价格下沉到 variant）

Revision ID: 0018
Revises: 0017
Create Date: 2026-08-05

存量无规格商品不受影响：products.stock 仍是其库存来源，
只有建了 variant 的商品才从 variant 扣减。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0018"
down_revision: Union[str, None] = "0017"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NEW_COLUMNS = (
    ("products", "option_names",
     sa.Column("option_names", sa.JSON(), nullable=True)),
    ("order_items", "variant_id",
     sa.Column("variant_id", sa.String(36), nullable=False,
               server_default="")),
    ("order_items", "variant_sku",
     sa.Column("variant_sku", sa.String(64), nullable=False,
               server_default="")),
    ("order_items", "variant_label",
     sa.Column("variant_label", sa.String(255), nullable=False,
               server_default="")),
)


def _columns(bind, table: str) -> set:
    insp = inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    cache: dict = {}
    for table, column, spec in NEW_COLUMNS:
        cols = cache.setdefault(table, _columns(bind, table))
        if cols and column not in cols:
            op.add_column(table, spec)

    if "order_items" in inspect(bind).get_table_names():
        idx = {i["name"] for i in inspect(bind).get_indexes("order_items")}
        if "ix_order_items_variant_id" not in idx:
            op.create_index("ix_order_items_variant_id", "order_items",
                            ["variant_id"])

    if "product_variants" not in inspect(bind).get_table_names():
        op.create_table(
            "product_variants",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("product_id", sa.String(36), nullable=False),
            sa.Column("sku", sa.String(64), nullable=False),
            sa.Column("options", sa.JSON(), nullable=True),
            sa.Column("price_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("stock", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("weight_g", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("image_url", sa.String(512), nullable=False,
                      server_default=""),
            sa.Column("sort_order", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("active", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.ForeignKeyConstraint(["product_id"], ["products.id"]),
            sa.UniqueConstraint("tenant_id", "sku",
                                name="uq_product_variants_tenant_sku"),
        )
        op.create_index("ix_product_variants_tenant_id", "product_variants",
                        ["tenant_id"])
        op.create_index("ix_product_variants_product_id", "product_variants",
                        ["product_id"])


def downgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    if "product_variants" in insp.get_table_names():
        op.drop_index("ix_product_variants_product_id",
                      table_name="product_variants")
        op.drop_index("ix_product_variants_tenant_id",
                      table_name="product_variants")
        op.drop_table("product_variants")
    if "order_items" in insp.get_table_names():
        idx = {i["name"] for i in insp.get_indexes("order_items")}
        if "ix_order_items_variant_id" in idx:
            op.drop_index("ix_order_items_variant_id",
                          table_name="order_items")
    for table, column, _ in reversed(NEW_COLUMNS):
        if column in _columns(bind, table):
            op.drop_column(table, column)
