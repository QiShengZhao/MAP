"""三期批次 3B5-1：标注任务表（annotation_tasks）。

迁移号取自 docs/phase3/parallel-plan.md §4 预分配表：0119，
down_revision="0138"（3B 会话第三波预登记，见该表 0119/0140 两行）——
挂载点已在计划文档里预先核定，不在本任务内改动。

单表 ``annotation_tasks``，列语义见 ``app.domain.annotation_models``
模块 docstring；``target_run_id``/``target_case_id``/``eval_result_id``
三列外键指向 3B0-1 既有的 ``eval_registry_runs``/``eval_registry_cases``/
``eval_registry_results``（0117，位于 0138 的祖先链上，见该迁移文件），
``target_decision_id`` 指向 CATALOG 库的 ``agent_decisions.id``，跨逻辑库
不建物理外键（与 ``eval_registry_runs.candidate_id`` 同样处理）。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0119"
down_revision: Union[str, None] = "0138"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table("annotation_tasks"):
        op.create_table(
            "annotation_tasks",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("task_type", sa.String(24), nullable=False,
                      server_default="score"),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="pending", index=True),
            sa.Column("target_run_id", sa.String(36),
                      sa.ForeignKey("eval_registry_runs.id"), nullable=True,
                      index=True),
            sa.Column("target_case_id", sa.String(36),
                      sa.ForeignKey("eval_registry_cases.id"), nullable=True,
                      index=True),
            sa.Column("target_decision_id", sa.String(36), nullable=True,
                      index=True),
            sa.Column("instructions", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("claimed_by", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("claimed_at", sa.DateTime(), nullable=True),
            sa.Column("claim_ttl_seconds", sa.Integer(), nullable=False,
                      server_default="3600"),
            sa.Column("submitted_by", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("submitted_at", sa.DateTime(), nullable=True),
            sa.Column("submission_payload", sa.JSON(), nullable=False),
            sa.Column("expired_at", sa.DateTime(), nullable=True),
            sa.Column("eval_result_id", sa.String(36),
                      sa.ForeignKey("eval_registry_results.id"),
                      nullable=True),
            sa.Column("consent_scope", sa.String(24), nullable=False,
                      server_default="none"),
            sa.Column("source", sa.String(32), nullable=False,
                      server_default="human_annotation"),
            sa.Column("created_by", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
        op.create_index(
            "ix_annotation_tasks_tenant_status",
            "annotation_tasks", ["tenant_id", "status"])
        op.create_index(
            "ix_annotation_tasks_tenant_type",
            "annotation_tasks", ["tenant_id", "task_type"])

    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    if inspect(op.get_bind()).has_table("annotation_tasks"):
        op.drop_table("annotation_tasks")
