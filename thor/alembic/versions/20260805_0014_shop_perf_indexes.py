"""shop perf: orders 查询索引（webhook 反查 + 列表排序/趋势窗口）

Revision ID: 0014
Revises: 0013
Create Date: 2026-08-05
"""
from typing import Sequence, Union

import sqlalchemy as sa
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
OWNERSHIP_TABLE = "_alembic_owned_objects_0014"


def _ensure_ownership_table(bind) -> None:
    if OWNERSHIP_TABLE not in inspect(bind).get_table_names():
        op.create_table(
            OWNERSHIP_TABLE,
            sa.Column("revision", sa.String(16), nullable=False),
            sa.Column("object_type", sa.String(16), nullable=False),
            sa.Column("object_name", sa.String(128), nullable=False),
            sa.PrimaryKeyConstraint("revision", "object_type", "object_name"),
        )


def upgrade() -> None:
    bind = op.get_bind()
    _ensure_ownership_table(bind)
    existing = {ix["name"] for ix in inspect(bind).get_indexes("orders")}
    for name, col in INDEXES:
        if name not in existing:
            op.create_index(name, "orders", [col])
            bind.execute(sa.table(
                OWNERSHIP_TABLE,
                sa.column("revision", sa.String(16)),
                sa.column("object_type", sa.String(16)),
                sa.column("object_name", sa.String(128)),
            ).insert().values(
                revision=revision, object_type="index", object_name=name))


def downgrade() -> None:
    bind = op.get_bind()
    if OWNERSHIP_TABLE not in inspect(bind).get_table_names():
        return
    ownership = sa.table(
        OWNERSHIP_TABLE,
        sa.column("revision", sa.String(16)),
        sa.column("object_type", sa.String(16)),
        sa.column("object_name", sa.String(128)),
    )
    owned = list(bind.execute(sa.select(ownership.c.object_name).where(
        ownership.c.revision == revision,
        ownership.c.object_type == "index")).scalars())
    existing = {ix["name"] for ix in inspect(bind).get_indexes("orders")}
    for name in owned:
        if name in existing:
            op.drop_index(name, table_name="orders")
    bind.execute(ownership.delete().where(ownership.c.revision == revision))
    if not list(bind.execute(sa.select(ownership.c.revision).limit(1))):
        op.drop_table(OWNERSHIP_TABLE)
