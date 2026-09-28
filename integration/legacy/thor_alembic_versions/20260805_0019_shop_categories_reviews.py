"""shop: 商品分类与评价

Revision ID: 0019
Revises: 0018
Create Date: 2026-08-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0019"
down_revision: Union[str, None] = "0018"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _columns(bind, table: str) -> set:
    insp = inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if "category_id" not in _columns(bind, "products"):
        op.add_column("products", sa.Column(
            "category_id", sa.String(36), nullable=False, server_default=""))
        op.create_index("ix_products_category_id", "products", ["category_id"])

    tables = inspect(bind).get_table_names()
    if "shop_categories" not in tables:
        op.create_table(
            "shop_categories",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("slug", sa.String(64), nullable=False),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("description", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("parent_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("sort_order", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("active", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.UniqueConstraint("tenant_id", "slug",
                                name="uq_shop_categories_tenant_slug"),
        )
        op.create_index("ix_shop_categories_tenant_id", "shop_categories",
                        ["tenant_id"])
        op.create_index("ix_shop_categories_parent_id", "shop_categories",
                        ["parent_id"])

    if "product_reviews" not in tables:
        op.create_table(
            "product_reviews",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("product_id", sa.String(36), nullable=False),
            sa.Column("variant_sku", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("user_id", sa.String(36), nullable=False),
            sa.Column("order_id", sa.String(36), nullable=False),
            sa.Column("order_item_id", sa.String(36), nullable=False),
            sa.Column("rating", sa.Integer(), nullable=False,
                      server_default="5"),
            sa.Column("title", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("body", sa.Text(), nullable=False, server_default=""),
            sa.Column("display_name", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="pending"),
            sa.Column("reply", sa.Text(), nullable=False, server_default=""),
            sa.Column("reviewed_by", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            # 一个订单行只能评一次
            sa.UniqueConstraint("order_item_id",
                                name="uq_product_reviews_order_item"),
        )
        for col in ("tenant_id", "product_id", "user_id", "order_id",
                    "status", "created_at"):
            op.create_index(f"ix_product_reviews_{col}", "product_reviews",
                            [col])


def downgrade() -> None:
    bind = op.get_bind()
    tables = inspect(bind).get_table_names()
    if "product_reviews" in tables:
        for col in ("tenant_id", "product_id", "user_id", "order_id",
                    "status", "created_at"):
            op.drop_index(f"ix_product_reviews_{col}",
                          table_name="product_reviews")
        op.drop_table("product_reviews")
    if "shop_categories" in tables:
        op.drop_index("ix_shop_categories_parent_id",
                      table_name="shop_categories")
        op.drop_index("ix_shop_categories_tenant_id",
                      table_name="shop_categories")
        op.drop_table("shop_categories")
    if "category_id" in _columns(bind, "products"):
        op.drop_index("ix_products_category_id", table_name="products")
        op.drop_column("products", "category_id")
