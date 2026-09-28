"""shop: 跨境税费与关税（税规表 + 订单税费快照）

Revision ID: 0017
Revises: 0016
Create Date: 2026-08-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0017"
down_revision: Union[str, None] = "0016"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

ORDER_COLUMNS = (
    ("tax_cents", sa.Column("tax_cents", sa.Integer(), nullable=False,
                            server_default="0")),
    ("duty_cents", sa.Column("duty_cents", sa.Integer(), nullable=False,
                             server_default="0")),
    ("tax_rate_bps", sa.Column("tax_rate_bps", sa.Integer(), nullable=False,
                               server_default="0")),
    ("incoterm", sa.Column("incoterm", sa.String(8), nullable=False,
                           server_default="DDP")),
)


def _columns(bind, table: str) -> set:
    insp = inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    existing = _columns(bind, "orders")
    for name, spec in ORDER_COLUMNS:
        if existing and name not in existing:
            op.add_column("orders", spec)

    if "tax_rules" not in inspect(bind).get_table_names():
        op.create_table(
            "tax_rules",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("country", sa.String(2), nullable=False,
                      server_default=""),
            sa.Column("name", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("kind", sa.String(16), nullable=False,
                      server_default="vat"),
            sa.Column("rate_bps", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("duty_rate_bps", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("de_minimis_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("de_minimis_waives_tax", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("incoterm", sa.String(8), nullable=False,
                      server_default="DDP"),
            sa.Column("price_includes_tax", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("shipping_taxable", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("tax_id", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("active", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.Column("updated_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
            sa.UniqueConstraint("tenant_id", "country",
                                name="uq_tax_rules_tenant_country"),
        )
        op.create_index("ix_tax_rules_tenant_id", "tax_rules", ["tenant_id"])


def downgrade() -> None:
    bind = op.get_bind()
    if "tax_rules" in inspect(bind).get_table_names():
        op.drop_index("ix_tax_rules_tenant_id", table_name="tax_rules")
        op.drop_table("tax_rules")
    existing = _columns(bind, "orders")
    for name, _ in reversed(ORDER_COLUMNS):
        if name in existing:
            op.drop_column("orders", name)
