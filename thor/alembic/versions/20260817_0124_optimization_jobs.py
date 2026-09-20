"""三期批次 3C0-1：OptimizationJob 统一接口两表（optimization_jobs /
optimization_candidates，ADR-12 草案）。

迁移号取自 docs/phase3/parallel-plan.md §4 预分配表：0124–0125 预留给
「3C0 OptimizationJob/Candidate 表（含转-4 审计字段）」，本迁移用 0124，
两表一并建，0125 未动用。``down_revision="0113"``——任务书指定并经本
worktree 开工时实测核实（0108→0109→0110→0117→0111→0116→0137→0115→
0112→0118→0139→0138→0119→0140→0114→0113 单一 head）；号序≠链序是
本批次既有惯例（见 0111/0113/0114/0115/0137 等迁移文件内注释）。

列语义见 ``app.domain.optimization_models`` 模块 docstring。要点：

- ``optimization_candidates`` 是统一候选实体（prompt 变体/剧本版本/工具/
  路由策略共用），``experiment_id`` **可空**是 3D 实验关联钩子；
- ``human_confirmed_by/at/role`` 三列是转-4 审计三要素（谁/何时/什么
  身份）的逐列投影，完整 EvidenceRecord 形态留痕在 ``apply_audit`` JSON；
- 唯一约束随 ``op.create_table`` 内联声明（SQLite 方言不支持建表后
  ``op.create_unique_constraint``，与 0106/0117/0139 既有写法一致）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0124"
down_revision: Union[str, None] = "0113"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table("optimization_jobs"):
        op.create_table(
            "optimization_jobs",
            sa.Column("id", sa.String(64), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("kind", sa.String(64), nullable=False),
            sa.Column("status", sa.String(16), nullable=False, index=True),
            sa.Column("objective_metric", sa.String(128), nullable=False),
            sa.Column("objective_direction", sa.String(16), nullable=False),
            sa.Column("objective_description", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("search_space", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )

    if not _has_table("optimization_candidates"):
        op.create_table(
            "optimization_candidates",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("job_id", sa.String(64), nullable=False, index=True),
            sa.Column("candidate_key", sa.String(200), nullable=False),
            sa.Column("change_type", sa.String(16), nullable=False),
            sa.Column("rsi_level", sa.String(8), nullable=False),
            sa.Column("target", sa.String(200), nullable=False),
            sa.Column("params", sa.JSON(), nullable=False),
            sa.Column("payload", sa.JSON(), nullable=False),
            sa.Column("experiment_id", sa.String(36), nullable=True,
                      index=True),
            sa.Column("status", sa.String(16), nullable=False),
            sa.Column("score", sa.Float(), nullable=True),
            sa.Column("reward", sa.Float(), nullable=True),
            sa.Column("rank", sa.Integer(), nullable=True),
            sa.Column("failure_reason", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("applied", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("human_confirmed_by", sa.String(200), nullable=False,
                      server_default=""),
            sa.Column("human_confirmed_at", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("human_confirmed_role", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("apply_audit", sa.JSON(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "job_id", "candidate_key",
                name="uq_optimization_candidates_job_key"),
        )
        op.create_index(
            "ix_optimization_candidates_tenant_job",
            "optimization_candidates", ["tenant_id", "job_id"])

    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("optimization_candidates"):
        op.drop_table("optimization_candidates")
    if inspect(bind).has_table("optimization_jobs"):
        op.drop_table("optimization_jobs")
