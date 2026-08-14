"""二期批次 B · B2-4：打单批次记录行级拣配意图。

B2-3 让发货可以只发一部分，但「发哪几件」只存在于发货请求体里——建批次时没有
落库，仓库拿到的拣货单仍是「整单」。两处各说一套正是错发的来源：单子上写三件、
系统里只发一件。

本迁移给 ``erp_fulfillment_items`` 加两列：

- ``order_item_id``：空＝整单。**存量行与「不指定行」的批次都是这个形态**，
  所以不需要回填——空字符串本身就是正确语义，不是「未知」。
- ``qty``：0＝该行全部。仅在 ``order_item_id`` 非空时有意义。

这与 0083 / 0084 的处境不同：那两次的 0 对存量数据意思是「未知」，必须回填；
这次的空值本来就是对的。

Revision ID: 0085
Revises: 0084
Create Date: 2026-08-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0085"
down_revision: Union[str, None] = "0084"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "erp_fulfillment_items"
_COLUMNS = (
    ("order_item_id", sa.String(36), "''"),
    ("qty", sa.Integer(), "0"),
)


def upgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    if not insp.has_table(_TABLE):
        return                  # 0001 用 create_all 的环境，表由模型直接建
    existing = {c["name"] for c in insp.get_columns(_TABLE)}
    for name, type_, default in _COLUMNS:
        if name not in existing:
            op.add_column(_TABLE, sa.Column(name, type_, nullable=False,
                                            server_default=default))


def downgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    if not insp.has_table(_TABLE):
        return
    existing = {c["name"] for c in insp.get_columns(_TABLE)}
    for name, _type, _default in reversed(_COLUMNS):
        if name in existing:
            op.drop_column(_TABLE, name)
