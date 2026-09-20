"""二期批次 B · B3-7：订单已退税额落库。

B3-3 起退货连税一起退，但那笔税**只在退款当刻算了一次就扔掉**，账上没有任何
记录。后果是「退税不是平台自掏腰包、走销项冲减」这句话在申报时兑现不了——
拿不出退税明细就只能按原始销项税缴，退给买家的税真成了平台的损失
（docs/phase2/decisions/refund-tax.md §4 差距 3）。

本迁移给 ``orders`` 加一列：

- ``refunded_tax_cents``：已退金额里应冲减的销项税（分，累计）。

**存量订单不回填。** 这与 0083 的处境不同：那次的 0 对已发货订单是「未知」、
必须回填，因为发货量能从别处推出来；这次推不出来——历史退款没留税额拆分，
按今天的口径重算会把「当时按错口径退掉的」也算成合规冲减，等于用新口径伪造
历史凭据。0 在这里的语义是**无记录**，``scripts/refund_tax_ledger.py`` 只统计
本迁移之后产生的退款，历史部分另出差异报表。

Revision ID: 0086
Revises: 0085
Create Date: 2026-08-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0086"
down_revision: Union[str, None] = "0085"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "orders"
_COLUMN = "refunded_tax_cents"


def upgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    if not insp.has_table(_TABLE):
        return                  # 0001 用 create_all 的环境，表由模型直接建
    existing = {c["name"] for c in insp.get_columns(_TABLE)}
    if _COLUMN not in existing:
        op.add_column(_TABLE, sa.Column(_COLUMN, sa.Integer(), nullable=False,
                                        server_default="0"))


def downgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    if not insp.has_table(_TABLE):
        return
    if _COLUMN in {c["name"] for c in insp.get_columns(_TABLE)}:
        op.drop_column(_TABLE, _COLUMN)
