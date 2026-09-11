"""new-api 模型网关：billing_accounts 增加租户令牌与月度 token 配额字段

Revision ID: 0009
Revises: 0008
Create Date: 2026-08-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0009"
down_revision: Union[str, None] = "0008"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = [
    ("newapi_token_id", sa.String(64), ""),
    ("newapi_token_key", sa.String(128), ""),
    ("monthly_token_quota", sa.Integer(), "0"),
    ("tokens_used", sa.Integer(), "0"),
    ("quota_period_end", sa.DateTime(), None),
]


def upgrade() -> None:
    # 0001 用 create_all 建表（含当前模型全部字段），新库无需 ALTER；
    # 存量库逐列幂等补齐
    bind = op.get_bind()
    existing = {c["name"] for c in inspect(bind).get_columns("billing_accounts")}
    for name, typ, default in _COLUMNS:
        if name not in existing:
            op.add_column("billing_accounts", sa.Column(
                name, typ, nullable=default is None,
                server_default=default))


def downgrade() -> None:
    for name, _, _ in reversed(_COLUMNS):
        op.drop_column("billing_accounts", name)
