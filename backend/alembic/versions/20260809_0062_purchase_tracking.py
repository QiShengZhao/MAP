"""采购发货单轨迹轮询字段。

Revision ID: 0062
Revises: 0061
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0062"
down_revision: Union[str, None] = "0061"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_purchase_shipments")}
    for name, typ, default in (
        ("track17_number", sa.String(128), ""),
        ("tracking_status", sa.String(32), ""),
    ):
        if name not in columns:
            op.add_column("erp_purchase_shipments", sa.Column(
                name, typ, nullable=False, server_default=default))
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_purchase_shipments")}
    if "tracking_events" not in columns:
        op.add_column("erp_purchase_shipments", sa.Column(
            "tracking_events", sa.JSON(), nullable=False,
            server_default="[]"))
    if "last_polled_at" not in columns:
        op.add_column("erp_purchase_shipments", sa.Column(
            "last_polled_at", sa.DateTime(), nullable=True))
    if "last_error" not in columns:
        op.add_column("erp_purchase_shipments", sa.Column(
            "last_error", sa.Text(), nullable=False, server_default=""))


def downgrade() -> None:
    if op.get_bind().dialect.name == "sqlite":
        return
    columns = {c["name"] for c in inspect(op.get_bind()).get_columns(
        "erp_purchase_shipments")}
    for name in ("last_error", "last_polled_at", "tracking_events",
                 "tracking_status", "track17_number"):
        if name in columns:
            op.drop_column("erp_purchase_shipments", name)
