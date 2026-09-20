"""物流承运商主数据（支持多家）+ 订单级承运商。

新增 erp_carriers 表存放多家物流商/渠道主数据；
erp_fulfillment_items 增加 carrier 列，支持同一批次内订单分派不同物流商。
建表后重跑 RLS_SQL 补齐租户隔离策略。

Revision ID: 0051
Revises: 0050
Create Date: 2026-08-08
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0051"
down_revision: Union[str, None] = "0050"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if "erp_carriers" not in inspect(bind).get_table_names():
        op.create_table(
            "erp_carriers",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("code", sa.String(32), nullable=False, server_default=""),
            sa.Column("name", sa.String(128), nullable=False),
            sa.Column("type", sa.String(24), nullable=False, server_default="express"),
            sa.Column("api_type", sa.String(32), nullable=False, server_default="manual"),
            sa.Column("tracking_url", sa.Text(), nullable=False, server_default=""),
            sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("sort_order", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("config", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=True),
            sa.Column("updated_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("tenant_id", "code", name="uq_erp_carriers_tenant_code"),
        )
    columns = {c["name"] for c in inspect(bind).get_columns(
        "erp_fulfillment_items")}
    if "carrier" not in columns:
        with op.batch_alter_table("erp_fulfillment_items") as batch:
            batch.add_column(
                sa.Column("carrier", sa.String(64), nullable=False,
                          server_default=""))
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    columns = {c["name"] for c in inspect(bind).get_columns(
        "erp_fulfillment_items")}
    if "carrier" in columns:
        with op.batch_alter_table("erp_fulfillment_items") as batch:
            batch.drop_column("carrier")
    if "erp_carriers" in inspect(bind).get_table_names():
        op.drop_table("erp_carriers")
