"""二期批次 D · D3 库存完整性：预售 / 缺货登记 / 批次效期。"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0103"
down_revision: Union[str, None] = "0102"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table("erp_presale_windows"):
        op.create_table(
            "erp_presale_windows",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("product_id", sa.String(36), nullable=False, index=True),
            sa.Column("variant_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("starts_at", sa.DateTime(), nullable=True),
            sa.Column("ends_at", sa.DateTime(), nullable=True),
            sa.Column("sellable", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "product_id", "variant_id",
                                name="uq_erp_presale_windows_product_variant"),
        )
    if not _has_table("erp_backorders"):
        op.create_table(
            "erp_backorders",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("product_id", sa.String(36), nullable=False, index=True),
            sa.Column("variant_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("qty", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="pending", index=True),
            sa.Column("user_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("note", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
    if not _has_table("erp_inventory_lots"):
        op.create_table(
            "erp_inventory_lots",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("product_id", sa.String(36), nullable=False, index=True),
            sa.Column("variant_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("lot_no", sa.String(64), nullable=False),
            sa.Column("qty", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("locked_qty", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("expires_at", sa.DateTime(), nullable=True),
            sa.Column("received_at", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "lot_no",
                                name="uq_erp_inventory_lots_tenant_lot"),
        )
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    for name in ("erp_inventory_lots", "erp_backorders",
                 "erp_presale_windows"):
        if inspect(bind).has_table(name):
            op.drop_table(name)
