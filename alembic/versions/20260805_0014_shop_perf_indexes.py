"""shop perf: orders 查询索引（webhook 反查 + 列表排序/趋势窗口）

Revision ID: 0014
Revises: 0013
Create Date: 2026-08-05
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import inspect

revision: str = "0014"
down_revision: Union[str, None] = "0013"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

INDEXES = (
    ("ix_orders_waffo_order_id", "waffo_order_id"),
    ("ix_orders_created_at", "created_at"),
)


def upgrade() -> None:
    bind = op.get_bind()
    existing = {ix["name"] for ix in inspect(bind).get_indexes("orders")}
    for name, col in INDEXES:
        if name not in existing:
            op.create_index(name, "orders", [col])


def downgrade() -> None:
    for name, _ in INDEXES:
        op.drop_index(name, table_name="orders")
