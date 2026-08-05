"""shop: 访客下单（免登录结算 + 订单查询令牌）

Revision ID: 0020
Revises: 0019
Create Date: 2026-08-05

存量订单 user_id 非空、guest_* 为空，行为不变。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0020"
down_revision: Union[str, None] = "0019"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

NEW_COLUMNS = (
    ("guest_email", sa.Column("guest_email", sa.String(255), nullable=False,
                              server_default="")),
    ("guest_token_hash", sa.Column("guest_token_hash", sa.String(64),
                                   nullable=False, server_default="")),
)


def _columns(bind, table: str) -> set:
    insp = inspect(bind)
    if table not in insp.get_table_names():
        return set()
    return {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()
    existing = _columns(bind, "orders")
    if not existing:
        return
    for name, spec in NEW_COLUMNS:
        if name not in existing:
            op.add_column("orders", spec)
    idx = {i["name"] for i in inspect(bind).get_indexes("orders")}
    for name in ("guest_email", "guest_token_hash"):
        ix = f"ix_orders_{name}"
        if ix not in idx:
            op.create_index(ix, "orders", [name])


def downgrade() -> None:
    bind = op.get_bind()
    idx = {i["name"] for i in inspect(bind).get_indexes("orders")}
    for name in ("guest_email", "guest_token_hash"):
        ix = f"ix_orders_{name}"
        if ix in idx:
            op.drop_index(ix, table_name="orders")
    existing = _columns(bind, "orders")
    for name, _ in reversed(NEW_COLUMNS):
        if name in existing:
            op.drop_column("orders", name)
