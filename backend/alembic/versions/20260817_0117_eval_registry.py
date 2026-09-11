"""三期批次 3B0-1：EvalRegistry 持久化模型层。

11 实体（EvalSuite/EvalVersion/EvalDataset/EvalCase/Evaluator/
EvaluatorVersion/EvalRun/EvalResult/Evidence/Threshold/Gate 配置）合并落成
6 张表，映射与理由见 ``app.domain.eval_models`` 模块 docstring。

迁移号按 docs/phase3/parallel-plan.md §4 预分配表登记：0117，
down_revision=0110（该表 2026-08-17 由本会话重定基线，真实 head 是 0110
不是旧文档误记的 0108）。

唯一约束一律随 ``op.create_table`` 内联声明（``sa.UniqueConstraint`` 作为
表定义的一部分），不用建完表后再 ``op.create_unique_constraint``——后者
在 SQLite 下是 ``ALTER TABLE ADD CONSTRAINT``，SQLite 方言不支持，只能走
batch 模式；新建表场景下内联声明既避开这个坑，也是本仓库既有迁移
（如 0106 notifications）的写法。
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0117"
down_revision: Union[str, None] = "0110"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()

    if not _has_table("eval_registry_suites"):
        op.create_table(
            "eval_registry_suites",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("suite_key", sa.String(128), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False,
                      server_default="1"),
            sa.Column("domain", sa.String(32), nullable=False,
                      server_default=""),
            sa.Column("description", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("case_refs", sa.JSON(), nullable=False),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="active"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("created_by", sa.String(36), nullable=False,
                      server_default=""),
            sa.UniqueConstraint(
                "tenant_id", "suite_key", "version",
                name="uq_eval_registry_suites_tenant_key_version"),
        )
        op.create_index(
            "ix_eval_registry_suites_tenant_key",
            "eval_registry_suites", ["tenant_id", "suite_key"])

    if not _has_table("eval_registry_cases"):
        op.create_table(
            "eval_registry_cases",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("case_key", sa.String(128), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False,
                      server_default="1"),
            sa.Column("dataset_key", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("source", sa.String(16), nullable=False,
                      server_default="seed"),
            sa.Column("domain", sa.String(32), nullable=False,
                      server_default=""),
            sa.Column("tags", sa.JSON(), nullable=False),
            sa.Column("input_snapshot", sa.JSON(), nullable=False),
            sa.Column("assertions", sa.JSON(), nullable=False),
            sa.Column("scoring_fn", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("n_repeats", sa.Integer(), nullable=False,
                      server_default="3"),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="active"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "tenant_id", "case_key", "version",
                name="uq_eval_registry_cases_tenant_key_version"),
        )
        op.create_index(
            "ix_eval_registry_cases_tenant_dataset",
            "eval_registry_cases", ["tenant_id", "dataset_key"])
        op.create_index(
            "ix_eval_registry_cases_tenant_domain",
            "eval_registry_cases", ["tenant_id", "domain"])

    if not _has_table("eval_registry_evaluators"):
        op.create_table(
            "eval_registry_evaluators",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("evaluator_key", sa.String(128), nullable=False),
            sa.Column("version", sa.Integer(), nullable=False,
                      server_default="1"),
            sa.Column("kind", sa.String(24), nullable=False,
                      server_default="layer_b_scoring"),
            sa.Column("config", sa.JSON(), nullable=False),
            sa.Column("description", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="active"),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "tenant_id", "evaluator_key", "version",
                name="uq_eval_registry_evaluators_tenant_key_version"),
        )

    if not _has_table("eval_registry_runs"):
        op.create_table(
            "eval_registry_runs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("suite_id", sa.String(36),
                      sa.ForeignKey("eval_registry_suites.id"),
                      nullable=False, index=True),
            sa.Column("run_key", sa.String(128), nullable=False),
            sa.Column("trigger", sa.String(16), nullable=False,
                      server_default=""),
            sa.Column("change_type", sa.String(16), nullable=True),
            sa.Column("candidate_id", sa.String(36), nullable=True,
                      index=True),
            sa.Column("include_held_out", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("gate_passed", sa.Boolean(), nullable=True),
            sa.Column("pass_rate", sa.Float(), nullable=True),
            sa.Column("visible_pass_rate", sa.Float(), nullable=True),
            sa.Column("held_out_pass_rate", sa.Float(), nullable=True),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("completed_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "tenant_id", "run_key",
                name="uq_eval_registry_runs_tenant_run_key"),
        )

    if not _has_table("eval_registry_results"):
        op.create_table(
            "eval_registry_results",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("run_id", sa.String(36),
                      sa.ForeignKey("eval_registry_runs.id"),
                      nullable=False, index=True),
            sa.Column("case_id", sa.String(36),
                      sa.ForeignKey("eval_registry_cases.id"),
                      nullable=False, index=True),
            sa.Column("evaluator_id", sa.String(36),
                      sa.ForeignKey("eval_registry_evaluators.id"),
                      nullable=True),
            sa.Column("held_out", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("passed", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("soft_score", sa.Float(), nullable=False,
                      server_default="0"),
            sa.Column("compliance", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("approval_correct", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("attribution_valid", sa.Boolean(), nullable=False,
                      server_default=sa.true()),
            sa.Column("self_consistency", sa.Float(), nullable=False,
                      server_default="0"),
            sa.Column("action_efficiency", sa.Float(), nullable=False,
                      server_default="0"),
            sa.Column("cost_tokens", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("variance", sa.Float(), nullable=False,
                      server_default="0"),
            sa.Column("historical_agreement", sa.Float(), nullable=False,
                      server_default="0"),
            sa.Column("violated_assertions", sa.JSON(), nullable=False),
            sa.Column("evidence", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "run_id", "case_id",
                name="uq_eval_registry_results_run_case"),
        )

    if not _has_table("eval_registry_thresholds"):
        op.create_table(
            "eval_registry_thresholds",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False,
                      server_default="", index=True),
            sa.Column("suite_key", sa.String(128), nullable=False),
            sa.Column("baseline_score", sa.Float(), nullable=False,
                      server_default="0"),
            sa.Column("gate_threshold", sa.Float(), nullable=False,
                      server_default="1"),
            sa.Column("variance_ceiling", sa.Float(), nullable=False,
                      server_default="0.25"),
            sa.Column("held_out_ratio", sa.Float(), nullable=False,
                      server_default="0.2"),
            sa.Column("held_out_salt", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("gate_status", sa.String(16), nullable=False,
                      server_default="active"),
            sa.Column("frozen_reason", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("frozen_at", sa.DateTime(), nullable=True),
            sa.Column("approved_by", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("approved_at", sa.DateTime(), nullable=True),
            sa.Column("approval_reason", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint(
                "tenant_id", "suite_key",
                name="uq_eval_registry_thresholds_tenant_suite"),
        )

    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    # 先删有外键指向别的新表的，再删被指向的，避免降级顺序踩坑。
    for table in ("eval_registry_results", "eval_registry_runs",
                  "eval_registry_evaluators", "eval_registry_cases",
                  "eval_registry_suites", "eval_registry_thresholds"):
        if inspect(bind).has_table(table):
            op.drop_table(table)
