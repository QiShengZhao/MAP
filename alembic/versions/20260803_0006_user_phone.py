"""users.phone column + nullable email

Revision ID: 0006
Revises: 0005
Create Date: 2026-08-03
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0006"
down_revision: Union[str, None] = "0005"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    cols = {c["name"]: c for c in inspect(bind).get_columns("users")}
    # 手机号登录：新增 users.phone（唯一，可空）
    if "phone" not in cols:
        op.add_column("users", sa.Column("phone", sa.String(32), nullable=True))
        op.create_unique_constraint("uq_users_phone", "users", ["phone"])
    # 仅手机号注册的用户无邮箱：放开 users.email 的 NOT NULL
    if cols.get("email", {}).get("nullable") is False:
        op.alter_column("users", "email", existing_type=sa.String(255),
                        nullable=True)


def downgrade() -> None:
    op.alter_column("users", "email", existing_type=sa.String(255),
                    nullable=False)
    op.drop_constraint("uq_users_phone", "users", type_="unique")
    op.drop_column("users", "phone")
