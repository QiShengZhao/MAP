"""ERP 供应商报价、SKU 和价格历史。

Revision ID: 0048
Revises: 0047
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0048"
down_revision: Union[str, None] = "0047"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _add(table: str, column: sa.Column) -> None:
    names = {c["name"] for c in inspect(op.get_bind()).get_columns(table)}
    if column.name not in names:
        op.add_column(table, column)


def _create(name: str, *columns, **kwargs) -> None:
    if name not in inspect(op.get_bind()).get_table_names():
        op.create_table(name, *columns, **kwargs)


def upgrade() -> None:
    _add("erp_suppliers", sa.Column("source_channel", sa.String(32),
                                     nullable=False, server_default="manual"))
    _add("erp_suppliers", sa.Column("external_id", sa.String(128),
                                     nullable=False, server_default=""))
    _create(
        "erp_supplier_offers",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("supplier_id", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("source_channel", sa.String(32), nullable=False, index=True),
        sa.Column("seller_id", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("external_product_id", sa.String(128), nullable=False,
                  index=True),
        sa.Column("offer_id", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("external_sku", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("product_id", sa.String(36), nullable=False,
                  server_default="", index=True),
        sa.Column("variant_id", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("title", sa.String(255), nullable=False, server_default=""),
        sa.Column("unit_cost_cents", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("currency", sa.String(8), nullable=False,
                  server_default="USD"),
        sa.Column("moq", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("lead_time_days", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("available_qty", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("source_url", sa.String(1024), nullable=False,
                  server_default=""),
        sa.Column("status", sa.String(24), nullable=False,
                  server_default="active", index=True),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("first_seen_at", sa.DateTime(), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "source_channel",
                            "external_product_id", "offer_id",
                            "external_sku"),
        sa.Index("ix_erp_supplier_offers_tenant_product", "tenant_id",
                 "product_id", "status"),
    )
    _create(
        "erp_supplier_offer_prices",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("offer_id", sa.String(36), nullable=False, index=True),
        sa.Column("unit_cost_cents", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("currency", sa.String(8), nullable=False,
                  server_default="USD"),
        sa.Column("source_hash", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("captured_at", sa.DateTime(), nullable=False, index=True),
        sa.Index("ix_erp_supplier_offer_prices_offer_time", "offer_id",
                 "captured_at"),
    )


def downgrade() -> None:
    bind = op.get_bind()
    for name in ("erp_supplier_offer_prices", "erp_supplier_offers"):
        if name in inspect(bind).get_table_names():
            op.drop_table(name)
    if bind.dialect.name != "sqlite":
        for name in ("external_id", "source_channel"):
            if name in {c["name"] for c in inspect(bind).get_columns(
                    "erp_suppliers")}:
                op.drop_column("erp_suppliers", name)
