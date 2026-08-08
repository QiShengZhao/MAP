"""ERP 可靠性加固：采集任务 source_url 部分唯一索引（防重复采集）。

先清理存量重复（每租户每 URL 保留最新一条），再建部分唯一索引
（source_url != '' 且 status ∈ pending/processing/succeeded，
空 URL / 失败任务不受约束、可重试）。

Revision ID: 0037
Revises: 0036
Create Date: 2026-08-08
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text

revision: str = "0037"
down_revision: Union[str, None] = "0036"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        return
    op.execute(text("""
        DELETE FROM erp_collection_tasks a
        USING erp_collection_tasks b
        WHERE a.tenant_id = b.tenant_id
          AND a.source_url = b.source_url
          AND a.source_url != ''
          AND a.status IN ('pending', 'processing', 'succeeded')
          AND (a.created_at < b.created_at
               OR (a.created_at = b.created_at AND a.id < b.id))
    """))
    op.create_index("ix_erp_collection_tasks_tenant_url",
                    "erp_collection_tasks", ["tenant_id", "source_url"],
                    unique=True,
                    postgresql_where=text(
                        "source_url != '' AND status IN "
                        "('pending', 'processing', 'succeeded')"))


def downgrade() -> None:
    if op.get_bind().dialect.name == "postgresql":
        op.drop_index("ix_erp_collection_tasks_tenant_url",
                      table_name="erp_collection_tasks")
