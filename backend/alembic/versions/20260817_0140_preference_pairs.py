"""三期批次 3B5-3：Preference Pool 暂存表（preference_pairs）。

迁移号取自 docs/phase3/parallel-plan.md §4 预分配表：0140，
down_revision="0119"（3B 会话收尾波预登记，见该表 0140 一行："3B5-3
preference_pairs（PG 暂存，§34 治理字段）"，占用中；挂载点已在计划文档
里预先核定，不在本任务内改动，见任务说明"§4 已预登记勿改挂"）。0119
（3B5-1 annotation_tasks）是本迁移落地时的唯一 head，链条单头。

单表 ``preference_pairs``，列语义见 ``app.domain.preference_models``
模块 docstring；``origin_case_id``/``origin_task_id`` 两列外键指向
3B0-1/3B5-1 既有的 ``eval_registry_cases``/``annotation_tasks``（均随
PLATFORM 库，物理外键安全）。``chosen_decision_id``/``rejected_decision_id``
指向 CATALOG 库的 ``agent_decisions.id``，跨逻辑库不建物理外键（与
``annotation_tasks.target_decision_id`` 同样处理，见该迁移文件 0119）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0140"
down_revision: Union[str, None] = "0119"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table("preference_pairs"):
        op.create_table(
            "preference_pairs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("pair_key", sa.String(160), nullable=False,
                      server_default=""),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="rejected_only"),
            sa.Column("chosen_decision_id", sa.String(36), nullable=True,
                      index=True),
            sa.Column("chosen_snapshot", sa.JSON(), nullable=True),
            sa.Column("chosen_source", sa.String(32), nullable=False,
                      server_default=""),
            sa.Column("rejected_decision_id", sa.String(36), nullable=False,
                      index=True),
            sa.Column("rejected_snapshot", sa.JSON(), nullable=False),
            sa.Column("rejected_source", sa.String(32), nullable=False,
                      server_default=""),
            sa.Column("consent_scope", sa.String(24), nullable=False,
                      server_default="none"),
            sa.Column("source", sa.String(32), nullable=False,
                      server_default=""),
            sa.Column("origin_case_id", sa.String(36),
                      sa.ForeignKey("eval_registry_cases.id"), nullable=True),
            sa.Column("origin_task_id", sa.String(36),
                      sa.ForeignKey("annotation_tasks.id"), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            # 跨线修复（2026-08-17，Fable/3A 验收）：唯一约束内联——原先的
            # create_table 后接 op.create_unique_constraint 在 SQLite 上抛
            # NotImplementedError（0118 自己的 docstring 警告过的反模式），
            # test_migrations 三例全红。内联写法双方言等价，downgrade 不受影响。
            sa.UniqueConstraint("tenant_id", "pair_key",
                                name="uq_preference_pairs_tenant_key"),
        )
        op.create_index(
            "ix_preference_pairs_tenant_status",
            "preference_pairs", ["tenant_id", "status"])
        op.create_index(
            "ix_preference_pairs_tenant_source",
            "preference_pairs", ["tenant_id", "source"])

    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    if inspect(op.get_bind()).has_table("preference_pairs"):
        op.drop_table("preference_pairs")
