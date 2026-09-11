"""结算台账/提现单复合索引（按租户+时间/类型/状态查询加速）。

Revision ID: 0074
Revises: 0073_payout_external_ref
Create Date: 2026-08-09
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0074"
down_revision: Union[str, None] = "0073"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_INDEXES = [
    ("ix_seller_ledger_tenant_created", "seller_ledger_entries",
     ["tenant_id", "created_at"]),
    ("ix_seller_ledger_tenant_type", "seller_ledger_entries",
     ["tenant_id", "entry_type"]),
    ("ix_seller_payout_tenant_status", "seller_payouts",
     ["tenant_id", "status"]),
]


def _has_index(bind, table: str, name: str) -> bool:
    return any(i["name"] == name for i in inspect(bind).get_indexes(table))


def upgrade() -> None:
    bind = op.get_bind()
    for name, table, cols in _INDEXES:
        if not _has_index(bind, table, name):
            op.create_index(name, table, cols)


def downgrade() -> None:
    bind = op.get_bind()
    for name, table, _cols in _INDEXES:
        if _has_index(bind, table, name):
            op.drop_index(name, table_name=table)
