"""二期批次 C · 订单行保存捆绑子件快照，支持取消/回补。"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0098"
down_revision: Union[str, None] = "0097"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_column(table: str, column: str) -> bool:
    bind = op.get_bind()
    if not inspect(bind).has_table(table):
        return False
    return column in {item["name"] for item in inspect(bind).get_columns(table)}


def upgrade() -> None:
    if not _has_column("order_items", "bundle_components"):
        op.add_column("order_items", sa.Column(
            "bundle_components", sa.JSON(), nullable=False,
            server_default=sa.text("'[]'")))


def downgrade() -> None:
    if _has_column("order_items", "bundle_components"):
        op.drop_column("order_items", "bundle_components")
