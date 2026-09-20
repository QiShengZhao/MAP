"""商家结算（Shopify 式多商家）：订单卖家归属 + 台账流水 + 提现单。

Revision ID: 0071
Revises: 0070
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0071"
down_revision: Union[str, None] = "0070"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(bind, name: str) -> bool:
    return name in inspect(bind).get_table_names()


def _has_column(bind, table: str, col: str) -> bool:
    if not _has_table(bind, table):
        return False
    return col in {c["name"] for c in inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()

    # 1) 订单卖家归属：历史订单全部为平台自营，回填平台租户 id
    if not _has_column(bind, "orders", "seller_tenant_id"):
        op.add_column("orders", sa.Column("seller_tenant_id", sa.String(36),
                                          nullable=False, server_default=""))
        op.create_index("ix_orders_seller_tenant_id", "orders",
                        ["seller_tenant_id"])
        op.execute(
            "UPDATE orders SET seller_tenant_id = "
            "(SELECT id FROM tenants WHERE slug = 'platform' LIMIT 1) "
            "WHERE (seller_tenant_id IS NULL OR seller_tenant_id = '') "
            "AND EXISTS (SELECT 1 FROM tenants WHERE slug = 'platform')")

    # 2) 结算台账（不可变流水，余额 = SUM(amount_cents)）
    if not _has_table(bind, "seller_ledger_entries"):
        op.create_table(
            "seller_ledger_entries",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("entry_type", sa.String(32), nullable=False, index=True),
            sa.Column("ref_id", sa.String(36), nullable=False, index=True),
            sa.Column("order_no", sa.String(32), nullable=False,
                      server_default=""),
            sa.Column("amount_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("currency", sa.String(8), nullable=False,
                      server_default="USD"),
            sa.Column("commission_rate_bps", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("memo", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      index=True),
            sa.UniqueConstraint("ref_id", "entry_type",
                                name="uq_seller_ledger_ref_type"),
        )

    # 3) 提现单
    if not _has_table(bind, "seller_payouts"):
        op.create_table(
            "seller_payouts",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("amount_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("currency", sa.String(8), nullable=False,
                      server_default="USD"),
            sa.Column("status", sa.String(24), nullable=False,
                      server_default="requested", index=True),
            sa.Column("method", sa.String(32), nullable=False,
                      server_default="bank"),
            sa.Column("account_info", sa.String(512), nullable=False,
                      server_default=""),
            sa.Column("seller_note", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("admin_note", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      index=True),
            sa.Column("settled_at", sa.DateTime(), nullable=True),
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "sqlite":
        return
    for t in ("seller_payouts", "seller_ledger_entries"):
        if _has_table(bind, t):
            op.drop_table(t)
    if _has_column(bind, "orders", "seller_tenant_id"):
        op.drop_index("ix_orders_seller_tenant_id", table_name="orders")
        op.drop_column("orders", "seller_tenant_id")
