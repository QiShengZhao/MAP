"""ERP 刊登任务幂等约束。

Revision ID: 0033
Revises: 0032
Create Date: 2026-08-08
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import inspect, text

revision: str = "0033"
down_revision: Union[str, None] = "0032"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_INDEX = "ix_erp_listing_tasks_tenant_product_action"
_WHERE = "status IN ('pending', 'processing', 'succeeded')"


def upgrade() -> None:
    bind = op.get_bind()
    if _INDEX in {i["name"] for i in inspect(bind).get_indexes(
            "erp_listing_tasks")}:
        return
    if bind.dialect.name not in ("postgresql", "sqlite"):
        return
    op.create_index(
        _INDEX, "erp_listing_tasks",
        ["tenant_id", "product_id", "action"], unique=True,
        postgresql_where=text(_WHERE), sqlite_where=text(_WHERE))


def downgrade() -> None:
    bind = op.get_bind()
    if _INDEX in {i["name"] for i in inspect(bind).get_indexes(
            "erp_listing_tasks")}:
        op.drop_index(_INDEX, table_name="erp_listing_tasks")
