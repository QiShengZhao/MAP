"""三期批次 3B3-2：Reward 计算窄通路的 PG 暂存表（``reward_records``）。

``EvalResult`` + ``DecisionOutcome`` → reward → ``reward_records``。这不是
``fact_rewards``——全仓 grep 该表名只出现在 docs（``fact_rewards`` 归 D 线
3I 建，见 ``app.domain.reward_models.RewardRecord`` 模块 docstring）,本表
是那张表落地前的 PG 暂存,与 3B4-3「Hard Example 先落 PG 待迁清单」同一
精神。映射与理由见同一处 docstring；持久化操作面见
``agent.intelligence.reward.compute``（唯一合法写入函数 ``persist_reward``，
幂等键 ``(decision_id, spec_key, reward_version)``）。

迁移号：按审查会话补充指令分配 ``revision="0139"``（0138 已分配给并行在途
的 3B2-1「背离监控周报表」，本任务不占用）。``down_revision`` 实测取自
``backend/scripts/check_alembic_revisions.py``——本 worktree 于任务开工时
执行 ``git merge main`` 后单一 head 为 ``0118``（``alembic heads`` 核实，
119 个迁移无分叉），直接挂在其后，链条现为 ``...→0112→0118→0139``。

唯一约束随 ``op.create_table`` 内联声明（不用建完表后
``op.create_unique_constraint``——SQLite 方言不支持,新建表场景下内联声明
避开这个坑，与 0106/0117/0118 既有写法一致）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0139"
down_revision: Union[str, None] = "0118"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table("reward_records"):
        op.create_table(
            "reward_records",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("decision_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("spec_key", sa.String(128), nullable=False),
            sa.Column("reward_version", sa.Integer(), nullable=False),
            sa.Column("eval_run_id", sa.String(36), nullable=True),
            sa.Column("scalar_value", sa.Float(), nullable=False,
                      server_default="0"),
            sa.Column("components", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "decision_id", "spec_key", "reward_version",
                name="uq_reward_records_decision_spec_version"),
        )
        op.create_index(
            "ix_reward_records_spec_version",
            "reward_records", ["spec_key", "reward_version"])

    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("reward_records"):
        op.drop_table("reward_records")
