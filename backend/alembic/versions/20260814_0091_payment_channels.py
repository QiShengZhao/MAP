"""二期批次 B · B6-4：支付通道配置表。

通道从「代码分支 + env 密钥」变成一张表：管理端可配、免部署生效。
密钥列存的是 SecretBox 密文（信封 "v1:..."），明文永不入库也永不出库
（batchB-plan §8.2 三条硬规则）。

用 has_table 守卫：本仓早期迁移按**当时的 ORM 元数据**建表，新库在
0001 就会带出这张表，重复建会炸（同 0090 的 _has_column 之于列）。

Revision ID: 0091
Revises: 0090
Create Date: 2026-08-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0091"
down_revision: Union[str, None] = "0090"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("payment_channels"):
        return
    op.create_table(
        "payment_channels",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("provider", sa.String(16), nullable=False, unique=True),
        sa.Column("display_name", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("enabled", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column("countries", sa.JSON(), nullable=False),
        sa.Column("currencies", sa.JSON(), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False,
                  server_default="100"),
        sa.Column("secret_ciphertext", sa.Text(), nullable=False,
                  server_default=""),
        sa.Column("secret_masked", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("key_version", sa.String(8), nullable=False,
                  server_default=""),
        sa.Column("capabilities", sa.JSON(), nullable=False),
        sa.Column("last_error", sa.Text(), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
    )


def downgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("payment_channels"):
        op.drop_table("payment_channels")
