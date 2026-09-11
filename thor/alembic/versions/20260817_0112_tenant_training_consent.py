"""三期批次 3A0-6：``tenant_policies`` 加 ``training_consent`` 列（P3 不可
追溯项，ADR-20）。

某租户的 agent 数据是否允许训练共享模型必须是明确 Policy，不是默认行为
（plan.md §15.1 核心裁决照抄输入文档）——``training_consent`` 三态
none/own_models/shared_models，默认 ``none``。无 consent 记录的历史数据
合规上只能弃用，不做追溯认定（batch3A-plan.md §2.4）：这条约束体现在
``agent.intelligence.governance.consent`` 的硬闸函数里，不是本迁移的事——
本迁移只加列，存量行按列默认值回填为 ``none``（存量表加列，热点协议允许，
parallel-plan.md §3-1；这也是**唯一正确**的存量语义：迁移前的租户从未
表达过同意，标 none 而不是编造一个更宽松的值）。

迁移号按 parallel-plan.md §4 预分配表取 **0112**（3A0-6 专属号段）。

Revision ID: 0112
Revises: 0115

⚠️ down_revision 挂点两次校准（2026-08-17）：
① 预分配表登记 0112 时链条还只到 0111（3A0-4）；本迁移落地时
``python -m alembic heads`` 实测单头已推进到 **0137**（3B0-2 eval_cases
回填，链条 0110→0117→0111→0116→0137），最初直接挂在 0137 之后。
② 同一工作树内并行的 3A0-8b 会话（GuardTarget 持久化，见
``20260817_0115_guard_targets.py``）与本迁移**同时**把 down_revision 挂到
0137，产生双头（0112/0115 并列）。按本仓库既定的「号序≠链序、后落地者
重挂」协议（0111/0116/0137 三个文件头都有同款记录）：两边互不触碰对方
文件，由本迁移（在双头被发现的那一刻，本文件仍在同一会话内可改）重挂到
0115 之后，链条收敛为单头 0137→0115→0112。若验收时又有新迁移抢先落在
0115 之后，按同一协议由后落地者继续重挂。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0112"
down_revision: Union[str, None] = "0115"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "tenant_policies"
_COLUMN = "training_consent"


def _has_table(bind) -> bool:
    return inspect(bind).has_table(_TABLE)


def _has_column(bind) -> bool:
    return _COLUMN in {c["name"] for c in inspect(bind).get_columns(_TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    # 0001 的 create_all 建**当前模型**的全部表——全新库跑到这一级时
    # tenant_policies 与 training_consent 列往往已经随模型定义一起建好，
    # 不加存在性判断会直接炸链（与 0116 decision_outcomes.window 同款坑，
    # 20260817_0116_decision_outcome_window.py 有先例记录）。
    if not _has_table(bind):
        return
    if not _has_column(bind):
        op.add_column(_TABLE, sa.Column(
            _COLUMN, sa.String(16), nullable=False, server_default="none"))


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind):
        return
    if _has_column(bind):
        op.drop_column(_TABLE, _COLUMN)
