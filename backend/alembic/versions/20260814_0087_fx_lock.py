"""二期批次 B · B5：汇率锁定。

``fx_rates`` 是**全局一行一币种、更新即覆盖**的当前值表，旧汇率一改就销毁。
订单侧此前没有任何汇率列，结算又跨币种直接加总 ``amount_cents``——于是三个
问题同时存在：下单后改汇率会改变历史订单的折算结论、对账时答不出「当时按什么
汇率算的」、多币种商家的余额是把欧元和美元直接相加得来的。

本迁移建立三处快照（docs/phase2/batchB-plan.md §7）：

- ``orders.fx_rate_to_usd`` / ``orders.base_amount_usd_cents``（B5-1）
  下单当刻锁定。**存量订单不回填**：今天的汇率不是它们下单时的汇率，回填等于
  伪造快照。默认值 1.0 / 0 的语义是「无快照」，折算侧据此回落到旧行为。
- ``fx_rate_history``（B5-2）生效期历史，旧值留档供对账回溯。
- ``seller_ledger_entries.fx_rate_to_usd`` / ``usd_amount_cents``（B5-3）
  记账时从**订单快照**取，不是记账当刻的汇率——同一笔订单的入账与冲回必须用
  同一个汇率，否则差额永远抹不平。0 = 无快照，跨币种汇总时据此拒绝相加。

Revision ID: 0087
Revises: 0086
Create Date: 2026-08-14
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0087"
down_revision: Union[str, None] = "0086"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_COLUMNS = {
    "orders": (
        ("fx_rate_to_usd", sa.Float(), "1.0"),
        ("base_amount_usd_cents", sa.Integer(), "0"),
    ),
    "seller_ledger_entries": (
        ("fx_rate_to_usd", sa.Float(), "0"),
        ("usd_amount_cents", sa.Integer(), "0"),
    ),
}
_HISTORY = "fx_rate_history"


def upgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    for table, columns in _COLUMNS.items():
        if not insp.has_table(table):
            continue            # 0001 用 create_all 的环境，表由模型直接建
        existing = {c["name"] for c in insp.get_columns(table)}
        for name, type_, default in columns:
            if name not in existing:
                op.add_column(table, sa.Column(name, type_, nullable=False,
                                               server_default=default))

    if not insp.has_table(_HISTORY):
        op.create_table(
            _HISTORY,
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("currency", sa.String(8), nullable=False, index=True),
            sa.Column("rate_to_usd", sa.Float(), nullable=False,
                      server_default="1.0"),
            sa.Column("source", sa.String(32), nullable=False,
                      server_default="static"),
            sa.Column("effective_from", sa.DateTime(), nullable=False,
                      index=True),
            # 空 = 当前生效段
            sa.Column("effective_to", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )


def downgrade() -> None:
    bind = op.get_bind()
    insp = inspect(bind)
    if insp.has_table(_HISTORY):
        # 降级会丢掉全部历史汇率段，且无法从 fx_rates 重建（那里只有当前值）。
        # 与 0084 去 unique 约束同理：先看有没有数据，有就拒绝静默丢弃。
        rows = bind.execute(sa.text(f"SELECT COUNT(*) FROM {_HISTORY}")).scalar()
        if rows:
            raise RuntimeError(
                f"{_HISTORY} 有 {rows} 条历史汇率段，降级会永久丢失且无法重建。"
                "确认要丢弃请先手工导出并清空该表。")
        op.drop_table(_HISTORY)
    for table, columns in _COLUMNS.items():
        if not insp.has_table(table):
            continue
        existing = {c["name"] for c in insp.get_columns(table)}
        for name, _type, _default in reversed(columns):
            if name in existing:
                op.drop_column(table, name)
