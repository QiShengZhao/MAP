"""二期批次 E · E3 B2B 批发：阶梯价 / 报价单 / 报价行。"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0108"
down_revision: Union[str, None] = "0107"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table("b2b_price_tiers"):
        op.create_table(
            "b2b_price_tiers",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("product_id", sa.String(36), nullable=False, index=True),
            sa.Column("variant_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("name", sa.String(64), nullable=False, server_default=""),
            sa.Column("min_qty", sa.Integer(), nullable=False,
                      server_default="1"),
            sa.Column("unit_price_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("currency", sa.String(8), nullable=False,
                      server_default="USD"),
            sa.Column("active", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "product_id", "min_qty",
                                name="uq_b2b_price_tiers_tenant_product_min"),
        )
    if not _has_table("b2b_quote_requests"):
        op.create_table(
            "b2b_quote_requests",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("contact_id", sa.String(36), nullable=False, index=True),
            sa.Column("quote_no", sa.String(32), nullable=False),
            sa.Column("status", sa.String(24), nullable=False,
                      server_default="draft", index=True),
            sa.Column("currency", sa.String(8), nullable=False,
                      server_default="USD"),
            sa.Column("subtotal_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("discount_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("tax_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("total_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("credit_terms_days", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("moq", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("notes", sa.Text(), nullable=False, server_default=""),
            sa.Column("requested_by", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("approved_by", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("approved_at", sa.DateTime(), nullable=True),
            sa.Column("expires_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "quote_no",
                                name="uq_b2b_quote_requests_tenant_no"),
        )
    if not _has_table("b2b_quote_lines"):
        op.create_table(
            "b2b_quote_lines",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("quote_id", sa.String(36), nullable=False, index=True),
            sa.Column("product_id", sa.String(36), nullable=False, index=True),
            sa.Column("variant_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("qty", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("unit_price_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("line_total_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    for name in ("b2b_quote_lines", "b2b_quote_requests", "b2b_price_tiers"):
        if inspect(bind).has_table(name):
            op.drop_table(name)
