"""二期批次 D · D2 分仓路由：仓库路由能力字段 + 运单发货仓。

只为仓库增加路由字段（priority / carriers），并给运单/运单明细补
warehouse_id。不建新表；新库跑到这里时列可能已由 0001 的 create_all
建好，因此逐列 has_column 守卫。

Revision ID: 0100
Revises: 0099
Create Date: 2026-08-15
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0100"
down_revision: Union[str, None] = "0099"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def _has_column(table: str, column: str) -> bool:
    bind = op.get_bind()
    if not inspect(bind).has_table(table):
        return False
    return column in {c["name"] for c in inspect(bind).get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    if _has_table("erp_warehouses"):
        if not _has_column("erp_warehouses", "priority"):
            op.add_column("erp_warehouses", sa.Column(
                "priority", sa.Integer(), nullable=False, server_default="0"))
        if not _has_column("erp_warehouses", "carriers"):
            op.add_column("erp_warehouses", sa.Column(
                "carriers", sa.JSON(), nullable=True))
    if _has_table("shipments"):
        if not _has_column("shipments", "warehouse_id"):
            op.add_column("shipments", sa.Column(
                "warehouse_id", sa.String(36), nullable=False,
                server_default=""))
            op.create_index("ix_shipments_warehouse_id", "shipments",
                            ["warehouse_id"])
    if _has_table("shipment_items"):
        if not _has_column("shipment_items", "warehouse_id"):
            op.add_column("shipment_items", sa.Column(
                "warehouse_id", sa.String(36), nullable=False,
                server_default=""))
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    if _has_table("shipment_items"):
        with op.batch_alter_table("shipment_items") as batch:
            if _has_column("shipment_items", "warehouse_id"):
                batch.drop_column("warehouse_id")
    if _has_table("shipments"):
        if _has_column("shipments", "warehouse_id"):
            op.drop_index("ix_shipments_warehouse_id", table_name="shipments")
        with op.batch_alter_table("shipments") as batch:
            if _has_column("shipments", "warehouse_id"):
                batch.drop_column("warehouse_id")
    if _has_table("erp_warehouses"):
        with op.batch_alter_table("erp_warehouses") as batch:
            if _has_column("erp_warehouses", "carriers"):
                batch.drop_column("carriers")
            if _has_column("erp_warehouses", "priority"):
                batch.drop_column("priority")
