"""三期批次 3B2-1：Eval-prod 背离监控周报表。

迁移号取自由池首号 0138。``down_revision`` 链条校准（审查会话补充指令,
2026-08-17）：本 worktree 开工时 ``git merge main`` 实测单一 head 是
0137（``eval_cases_backfill``）,本文件最初挂在其后；随后并行落地 main
的 3B3-2（``0139_reward_records.py``,down=0118）把链条又叉开一支——
号序≠链序,0139 号比 0138 大但落在 0118 之后、与 0137 那支是另一条独立
分支。审查会话指示：0138 改挂在 **0139** 之后（不是 0137）,把两支重新
接回单头,链条现为 ``...→0118→0139→0138``。0137 那条分支（``eval_cases_
backfill``）与本表无内容依赖,只是号序上的巧合先后,挂载点改变不影响
本表任何列/约束。

worktree 内 ``test_migrations.py``/``check_alembic_revisions.py`` 若在
本次改动后仍报多头/断链,是预期的过渡态（0137 那条分支尚待审查会话在
合入 main 时统一核实/收口),不在本任务验证清单内。

新增单表 ``eval_registry_divergence_reports``——不并入既有 6 张
eval_registry_* 表，理由与列语义见
``app.domain.eval_models.EvalRegistryDivergenceReport`` 模块 docstring。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0138"
down_revision: Union[str, None] = "0139"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table("eval_registry_divergence_reports"):
        op.create_table(
            "eval_registry_divergence_reports",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("suite_key", sa.String(128), nullable=False),
            sa.Column("domain", sa.String(32), nullable=False,
                      server_default=""),
            sa.Column("report_key", sa.String(160), nullable=False,
                      server_default=""),
            sa.Column("status", sa.String(24), nullable=False,
                      server_default=""),
            sa.Column("window_days", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("window_start", sa.DateTime(), nullable=False),
            sa.Column("window_end", sa.DateTime(), nullable=False),
            sa.Column("eval_run_count", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("eval_pass_rate", sa.Float(), nullable=True),
            sa.Column("prod_settled_count", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("prod_hit_count", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("prod_miss_count", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("prod_hit_rate", sa.Float(), nullable=True),
            sa.Column("gap", sa.Float(), nullable=True),
            sa.Column("divergence_threshold", sa.Float(), nullable=False,
                      server_default="0"),
            sa.Column("min_settled_samples", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("correlation", sa.Float(), nullable=True),
            sa.Column("correlation_n_buckets", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("alerted", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("gate_frozen", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("detail", sa.Text(), nullable=False, server_default=""),
            sa.Column("generated_at", sa.DateTime(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "tenant_id", "suite_key", "report_key",
                name="uq_eval_registry_divergence_tenant_suite_report"),
        )
        op.create_index(
            "ix_eval_registry_divergence_tenant_suite",
            "eval_registry_divergence_reports", ["tenant_id", "suite_key"])

    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    if inspect(op.get_bind()).has_table("eval_registry_divergence_reports"):
        op.drop_table("eval_registry_divergence_reports")
