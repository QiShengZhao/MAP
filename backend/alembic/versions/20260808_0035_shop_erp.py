"""shop ERP 数据模型：对标店小秘的一站式电商运营服务。

新增 12 张 erp_* 表（供应商/商品扩展/仓库/库存/库存流水/采集任务/搬家任务/
刊登任务/采购单/采购明细/打单批次/批次明细）。全部带 tenant_id，
建表后在 postgresql 下执行 RLS_SQL（幂等）自动补齐租户隔离策略。

Revision ID: 0035
Revises: 0034
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0035"
down_revision: Union[str, None] = "0034"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _create_table_if_missing(existing, name, *cols, **kw):
    if name not in existing:
        op.create_table(name, *cols, **kw)


def upgrade() -> None:
    bind = op.get_bind()
    existing = set(inspect(bind).get_table_names())
    pk = sa.String(36)

    _create_table_if_missing(existing,         "erp_suppliers",
        sa.Column("id", pk, primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("contact_person", sa.String(64), nullable=False, server_default=""),
        sa.Column("phone", sa.String(32), nullable=False, server_default=""),
        sa.Column("email", sa.String(255), nullable=False, server_default=""),
        sa.Column("country", sa.String(64), nullable=False, server_default=""),
        sa.Column("payment_terms", sa.String(32), nullable=False, server_default="Net30"),
        sa.Column("rating", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "name", name="uq_erp_suppliers_tenant_name"),
    )

    _create_table_if_missing(existing,         "erp_product_extras",
        sa.Column("id", pk, primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("product_id", sa.String(36), nullable=False, index=True),
        sa.Column("barcode", sa.String(64), nullable=False, server_default=""),
        sa.Column("purchase_price_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("supplier_id", sa.String(36), nullable=False, server_default=""),
        sa.Column("source_channel", sa.String(32), nullable=False, server_default="self"),
        sa.Column("source_url", sa.String(512), nullable=False, server_default=""),
        sa.Column("tags", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "product_id", name="uq_erp_product_extras_tenant_product"),
    )

    _create_table_if_missing(existing,         "erp_warehouses",
        sa.Column("id", pk, primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("code", sa.String(32), nullable=False),
        sa.Column("region", sa.String(64), nullable=False, server_default=""),
        sa.Column("is_default", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("active", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "code", name="uq_erp_warehouses_tenant_code"),
    )

    _create_table_if_missing(existing,         "erp_inventory",
        sa.Column("id", pk, primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("warehouse_id", sa.String(36), nullable=False, index=True),
        sa.Column("product_id", sa.String(36), nullable=False, index=True),
        sa.Column("variant_id", sa.String(36), nullable=False, server_default="", index=True),
        sa.Column("qty", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("locked_qty", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("warehouse_id", "product_id", "variant_id",
                            name="uq_erp_inventory_wh_product_variant"),
        sa.Index("ix_erp_inventory_tenant_product", "tenant_id", "product_id"),
    )

    _create_table_if_missing(existing,         "erp_stock_movements",
        sa.Column("id", pk, primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("type", sa.String(24), nullable=False, index=True),
        sa.Column("qty", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("product_id", sa.String(36), nullable=False, index=True),
        sa.Column("variant_id", sa.String(36), nullable=False, server_default=""),
        sa.Column("warehouse_id", sa.String(36), nullable=False, server_default=""),
        sa.Column("from_warehouse_id", sa.String(36), nullable=False, server_default=""),
        sa.Column("to_warehouse_id", sa.String(36), nullable=False, server_default=""),
        sa.Column("reason", sa.String(255), nullable=False, server_default=""),
        sa.Column("ref_id", sa.String(64), nullable=False, server_default=""),
        sa.Column("created_by", sa.String(36), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
        sa.Index("ix_erp_stock_movements_wh_product", "warehouse_id", "product_id", "created_at"),
    )

    _create_table_if_missing(existing,         "erp_collection_tasks",
        sa.Column("id", pk, primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("source_channel", sa.String(32), nullable=False, server_default="self"),
        sa.Column("source_url", sa.String(512), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending", index=True),
        sa.Column("product_id", sa.String(36), nullable=False, server_default=""),
        sa.Column("result_json", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Index("ix_erp_collection_tasks_tenant_status", "tenant_id", "status", "created_at"),
    )

    _create_table_if_missing(existing,         "erp_migration_tasks",
        sa.Column("id", pk, primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("name", sa.String(128), nullable=False, server_default=""),
        sa.Column("source_product_ids", sa.JSON(), nullable=False),
        sa.Column("target_category_id", sa.String(36), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending", index=True),
        sa.Column("migrated_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("result_json", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )

    _create_table_if_missing(existing,         "erp_listing_tasks",
        sa.Column("id", pk, primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("product_id", sa.String(36), nullable=False, index=True),
        sa.Column("target_channel", sa.String(32), nullable=False, server_default="self"),
        sa.Column("action", sa.String(16), nullable=False, server_default="publish"),
        sa.Column("plan_time", sa.DateTime(), nullable=True),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending", index=True),
        sa.Column("result_json", sa.JSON(), nullable=False),
        sa.Column("error", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Index("ix_erp_listing_tasks_tenant_status", "tenant_id", "status", "created_at"),
    )

    _create_table_if_missing(existing,         "erp_purchase_orders",
        sa.Column("id", pk, primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("po_no", sa.String(32), nullable=False, unique=True),
        sa.Column("supplier_id", sa.String(36), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False, server_default="draft"),
        sa.Column("expected_at", sa.DateTime(), nullable=True),
        sa.Column("total_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.Index("ix_erp_purchase_orders_tenant_status", "tenant_id", "status", "created_at"),
    )

    _create_table_if_missing(existing,         "erp_purchase_items",
        sa.Column("id", pk, primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("purchase_order_id", sa.String(36), nullable=False, index=True),
        sa.Column("product_id", sa.String(36), nullable=False, index=True),
        sa.Column("variant_id", sa.String(36), nullable=False, server_default=""),
        sa.Column("qty", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("unit_price_cents", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("received_qty", sa.Integer(), nullable=False, server_default="0"),
        sa.Index("ix_erp_purchase_items_po", "purchase_order_id"),
    )

    _create_table_if_missing(existing,         "erp_fulfillment_batches",
        sa.Column("id", pk, primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("name", sa.String(128), nullable=False, server_default=""),
        sa.Column("carrier", sa.String(64), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False, server_default="draft"),
        sa.Column("order_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("print_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )

    _create_table_if_missing(existing,         "erp_fulfillment_items",
        sa.Column("id", pk, primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("batch_id", sa.String(36), nullable=False, index=True),
        sa.Column("order_id", sa.String(36), nullable=False, index=True),
        sa.Column("order_no", sa.String(32), nullable=False, server_default=""),
        sa.Column("status", sa.String(24), nullable=False, server_default="pending"),
        sa.Column("tracking_no", sa.String(128), nullable=False, server_default=""),
        sa.Column("shipped_at", sa.DateTime(), nullable=True),
        sa.Index("ix_erp_fulfillment_items_batch", "batch_id"),
        sa.Index("ix_erp_fulfillment_items_order", "order_id"),
    )

    # 补齐新表的租户 RLS 策略（幂等）
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    """按依赖逆序删表。RLS 策略随表删除自动消失，无需额外处理。"""
    op.drop_table("erp_fulfillment_items")
    op.drop_table("erp_fulfillment_batches")
    op.drop_table("erp_purchase_items")
    op.drop_table("erp_purchase_orders")
    op.drop_table("erp_listing_tasks")
    op.drop_table("erp_migration_tasks")
    op.drop_table("erp_collection_tasks")
    op.drop_table("erp_stock_movements")
    op.drop_table("erp_inventory")
    op.drop_table("erp_warehouses")
    op.drop_table("erp_product_extras")
    op.drop_table("erp_suppliers")
