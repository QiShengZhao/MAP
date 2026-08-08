"""zone currency + product zone prices

Revision ID: 0034
Revises: 0033
Create Date: 2026-08-07
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0034"
down_revision: Union[str, None] = "0033"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    cols = {c["name"] for c in inspect(bind).get_columns("shipping_zones")} \
        if "shipping_zones" in tables else set()
    if "shipping_zones" in tables and "currency" not in cols:
        op.add_column("shipping_zones",
                      sa.Column("currency", sa.String(8), nullable=False,
                                server_default="USD"))
    if "shipping_zones" in tables and "warehouse" not in cols:
        op.add_column("shipping_zones",
                      sa.Column("warehouse", sa.String(64), nullable=False,
                                server_default=""))
    if "product_zone_prices" not in tables:
        op.create_table(
            "product_zone_prices",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("product_id", sa.String(36), nullable=False),
            sa.Column("zone_id", sa.String(36), nullable=False),
            sa.Column("price_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("currency", sa.String(8), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("product_id", "zone_id",
                                name="uq_product_zone_prices_product_zone"),
        )
        op.create_index("ix_product_zone_prices_product_id",
                        "product_zone_prices", ["product_id"])
        op.create_index("ix_product_zone_prices_zone",
                        "product_zone_prices", ["zone_id"])


def downgrade() -> None:
    bind = op.get_bind()
    tables = set(inspect(bind).get_table_names())
    if "product_zone_prices" in tables:
        op.drop_table("product_zone_prices")
    cols = {c["name"] for c in inspect(bind).get_columns("shipping_zones")} \
        if "shipping_zones" in tables else set()
    if "warehouse" in cols:
        op.drop_column("shipping_zones", "warehouse")
    if "currency" in cols:
        op.drop_column("shipping_zones", "currency")
