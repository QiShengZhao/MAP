"""二期收口批次：RSI 部署史持久化（pacing 限速规则读史用）。"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0109"
down_revision: Union[str, None] = "0108"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table("rsi_deployment_records"):
        op.create_table(
            "rsi_deployment_records",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("env", sa.String(16), nullable=False),
            sa.Column("resource_key", sa.String(200), nullable=False),
            sa.Column("level", sa.String(8), nullable=False,
                      server_default=""),
            sa.Column("change_summary", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("deployed_at", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index(
            "ix_rsi_deployment_records_env_resource",
            "rsi_deployment_records", ["tenant_id", "env", "resource_key"])
        op.create_index(
            "ix_rsi_deployment_records_env_deployed_at",
            "rsi_deployment_records", ["tenant_id", "env", "deployed_at"])
        op.create_index(
            "ix_rsi_deployment_records_deployed_at",
            "rsi_deployment_records", ["deployed_at"])
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("rsi_deployment_records"):
        op.drop_table("rsi_deployment_records")
