"""采购发票金额对账。

Revision ID: 0058
Revises: 0057
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0058"
down_revision: Union[str, None] = "0057"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    tables = inspect(op.get_bind()).get_table_names()
    if "erp_purchase_reconciliations" in tables:
        return
    op.create_table(
        "erp_purchase_reconciliations",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
        sa.Column("purchase_order_id", sa.String(36), nullable=False,
                  index=True),
        sa.Column("invoice_no", sa.String(128), nullable=False),
        sa.Column("currency", sa.String(8), nullable=False,
                  server_default="USD"),
        sa.Column("order_amount_cents", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("invoice_amount_cents", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("variance_cents", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("status", sa.String(24), nullable=False,
                  server_default="pending", index=True),
        sa.Column("note", sa.Text(), nullable=False, server_default=""),
        sa.Column("matched_at", sa.DateTime(), nullable=True),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "invoice_no"),
    )
    op.create_index("ix_erp_purchase_reconciliations_tenant_status",
                    "erp_purchase_reconciliations",
                    ["tenant_id", "status", "created_at"])


def downgrade() -> None:
    if op.get_bind().dialect.name != "sqlite":
        tables = inspect(op.get_bind()).get_table_names()
        if "erp_purchase_reconciliations" in tables:
            op.drop_table("erp_purchase_reconciliations")
