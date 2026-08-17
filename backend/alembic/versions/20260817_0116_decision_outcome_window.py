"""三期批次 3A0-5：decision_outcomes 加 window 列（多窗口结算留接口）。

Outcome 结算器窄通路只结算 "primary" 窗口（= playbook.observation_window
那一行）；7d/30d/90d 等额外窗口留接口，本迁移只加列不建索引之外的东西
——存量表加列，遵循「热点协议允许的加列」（parallel-plan.md §3-1）。

``window`` 默认 "primary"：加这一列之前表里唯一写入方是零（结算器至今
未上线），所以不存在需要回填的历史行；default server_default 仍然给上，
是给「万一有别的路径已经写过行」兜底，不依赖「表当前是空的」这个易碎前提。

Unique(decision_id, window) 是结算器重入幂等的最后一道防线（详见
``backend/app/intelligence/outcome/settler.py`` 与 batch3A-plan.md §2.3
TASK 3A0-5「Tests First」）。

Revision ID: 0116
Revises: 0111
Create Date: 2026-08-17

⚠️ down_revision 指向 0111（3A0-4 版本表迁移，按 parallel-plan.md §4 预分配
表 2026-08-17 状态为「预留」，与本任务同批并行开发，落地顺序不定）。若验收
时 0111 尚未合入 head 链，需要由验收者把 down_revision 改成彼时的真实 head
并回写 parallel-plan.md §4（三期并行协作协议，与二期 0078/0079 撞号先例
同一处置方式）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0116"
down_revision: Union[str, None] = "0111"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_TABLE = "decision_outcomes"
_COLUMN = "window"
_CONSTRAINT = "uq_decision_outcomes_decision_window"


def _has_table(bind) -> bool:
    return inspect(bind).has_table(_TABLE)


def _has_column(bind) -> bool:
    return _COLUMN in {c["name"] for c in inspect(bind).get_columns(_TABLE)}


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind):
        return
    if not _has_column(bind):
        op.add_column(_TABLE, sa.Column(
            "window", sa.String(16), nullable=False, server_default="primary"))
    existing = {c["name"] for c in inspect(bind).get_unique_constraints(_TABLE)}
    if _CONSTRAINT not in existing:
        with op.batch_alter_table(_TABLE) as batch:
            batch.create_unique_constraint(
                _CONSTRAINT, ["decision_id", "window"])


def downgrade() -> None:
    bind = op.get_bind()
    if not _has_table(bind):
        return
    existing = {c["name"] for c in inspect(bind).get_unique_constraints(_TABLE)}
    if _CONSTRAINT in existing:
        with op.batch_alter_table(_TABLE) as batch:
            batch.drop_constraint(_CONSTRAINT, type_="unique")
    if _has_column(bind):
        op.drop_column(_TABLE, _COLUMN)
