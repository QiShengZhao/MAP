"""二期批次 A · N1-N4：漏斗归因字段扩展 + agent 决策/结果/轨迹落库。

不可追溯四项（docs/phase2/plan.md §5.0）——推迟一年就少一年数据，与 agent
能力强弱无关，只是「开始记录」：

- N1 漏斗埋点字段扩展（含 env）+ shop_sessions
- N2 agent_decisions / decision_outcomes 表结构
- N3 驳回样本自动捕获（复用 agent_decisions.status=rejected，见
  MAPstore/services/shop_erp/api.py reject_agent_run）
- N4 轨迹存储格式（agent_trajectories，L-E 数据管道，只建管道不训练）

建表/加字段后统一重跑 RLS_SQL（幂等）补租户隔离策略。

Revision ID: 0082
Revises: 0081
Create Date: 2026-08-12
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0082"
down_revision: Union[str, None] = "0081"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(bind, table: str) -> bool:
    return inspect(bind).has_table(table)


def _has_column(bind, table: str, column: str) -> bool:
    return column in {c["name"] for c in inspect(bind).get_columns(table)}


_FUNNEL_STR_COLUMNS = (
    ("utm_source", 128), ("utm_medium", 128), ("utm_campaign", 128),
    ("referrer", 512), ("device", 16), ("country", 2),
    ("placement", 64), ("variant_id", 64),
)


def upgrade() -> None:
    bind = op.get_bind()

    # ---- N1: shop_funnel_events 归因字段扩展 ----
    if not _has_column(bind, "shop_funnel_events", "env"):
        op.add_column("shop_funnel_events", sa.Column(
            "env", sa.String(8), nullable=False, server_default="prod"))
    for col, length in _FUNNEL_STR_COLUMNS:
        if not _has_column(bind, "shop_funnel_events", col):
            op.add_column("shop_funnel_events", sa.Column(
                col, sa.String(length), nullable=False, server_default=""))

    # 所有漏斗查询都先按 env 过滤，env 必须进复合索引而不只是普通列——
    # 否则 sim 数据量起来后 prod 的聚合会连带全表扫（batch0-plan §1.1）。
    if "ix_shop_funnel_tenant_env_created" not in {
            i["name"] for i in inspect(bind).get_indexes("shop_funnel_events")}:
        op.create_index("ix_shop_funnel_tenant_env_created",
                        "shop_funnel_events",
                        ["tenant_id", "env", "created_at"])

    # ---- N1: shop_sessions（首末次触点分开存，见 batch0-plan.md §1.2）----
    if not _has_table(bind, "shop_sessions"):
        op.create_table(
            "shop_sessions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("session_id", sa.String(64), nullable=False),
            sa.Column("env", sa.String(8), nullable=False,
                      server_default="prod"),
            sa.Column("first_utm_source", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("first_utm_medium", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("first_utm_campaign", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("last_utm_source", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("last_utm_medium", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("last_utm_campaign", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("landing_path", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("referrer", sa.String(512), nullable=False,
                      server_default=""),
            sa.Column("device", sa.String(16), nullable=False,
                      server_default=""),
            sa.Column("country", sa.String(2), nullable=False,
                      server_default=""),
            sa.Column("locale", sa.String(16), nullable=False,
                      server_default=""),
            sa.Column("user_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("converted_order_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("started_at", sa.DateTime(), nullable=False),
            sa.Column("last_seen_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "session_id",
                                name="uq_shop_sessions_tenant_session"),
        )
        op.create_index("ix_shop_sessions_tenant_id", "shop_sessions",
                        ["tenant_id"])
        op.create_index("ix_shop_sessions_session_id", "shop_sessions",
                        ["session_id"])
        op.create_index("ix_shop_sessions_user_id", "shop_sessions",
                        ["user_id"])

    # ---- N2: agent_decisions ----
    if not _has_table(bind, "agent_decisions"):
        op.create_table(
            "agent_decisions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(8), nullable=False,
                      server_default="prod"),
            sa.Column("domain", sa.String(32), nullable=False,
                      server_default=""),
            sa.Column("agent_type", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("source", sa.String(32), nullable=False,
                      server_default=""),
            sa.Column("playbook_id", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("playbook_version", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("run_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("entity_type", sa.String(32), nullable=False,
                      server_default=""),
            sa.Column("entity_id", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("hypothesis", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("action", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("params", sa.JSON(), nullable=True),
            sa.Column("expected_signal", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("expected_direction", sa.String(8), nullable=False,
                      server_default=""),
            sa.Column("expected_min_delta", sa.Float(), nullable=False,
                      server_default="0"),
            sa.Column("confidence", sa.Float(), nullable=False,
                      server_default="0"),
            sa.Column("risk_level", sa.String(16), nullable=False,
                      server_default="low"),
            sa.Column("reversibility", sa.String(16), nullable=False,
                      server_default="reversible"),
            sa.Column("cost_estimate_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            # 结算三要素：lag 与 window 分列存，方法名决定结算器怎么取基线。
            # 合并或省略将来要改表 + 回填历史（batch0-plan §2.1）。
            sa.Column("activation_lag_sec", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("observation_window_sec", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("attribution_method", sa.String(24), nullable=False,
                      server_default=""),
            sa.Column("rollback_plan", sa.JSON(), nullable=True),
            sa.Column("status", sa.String(16), nullable=False,
                      server_default="proposed"),
            sa.Column("rejected_reason", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("snapshot_json", sa.JSON(), nullable=True),
            sa.Column("decided_by", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("decided_at", sa.DateTime(), nullable=True),
            sa.Column("acted_at", sa.DateTime(), nullable=True),
        )
        op.create_index("ix_agent_decisions_tenant_id", "agent_decisions",
                        ["tenant_id"])
        op.create_index("ix_agent_decisions_agent_type", "agent_decisions",
                        ["agent_type"])
        op.create_index("ix_agent_decisions_run_id", "agent_decisions",
                        ["run_id"])
        op.create_index("ix_agent_decisions_created_at", "agent_decisions",
                        ["created_at"])
        op.create_index("ix_agent_decisions_tenant_status",
                        "agent_decisions",
                        ["tenant_id", "status", "created_at"])
        op.create_index("ix_agent_decisions_tenant_env", "agent_decisions",
                        ["tenant_id", "env"])

    # ---- N2: decision_outcomes ----
    if not _has_table(bind, "decision_outcomes"):
        op.create_table(
            "decision_outcomes",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("decision_id", sa.String(36), nullable=False),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(8), nullable=False,
                      server_default="prod"),
            sa.Column("settle_at", sa.DateTime(), nullable=False),
            sa.Column("settled_at", sa.DateTime(), nullable=True),
            sa.Column("observed_signal", sa.String(128), nullable=False,
                      server_default=""),
            sa.Column("observed_delta", sa.Float(), nullable=True),
            sa.Column("baseline_value", sa.Float(), nullable=True),
            sa.Column("baseline_source", sa.String(24), nullable=False,
                      server_default=""),
            sa.Column("verdict", sa.String(16), nullable=False,
                      server_default=""),
            sa.Column("confounded_reason", sa.String(64), nullable=False,
                      server_default=""),
            # inconclusive / confounded 一律 false——宁可丢样本，不可喂噪声。
            sa.Column("feeds_rsi", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("actual_cost_cents", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("notes", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_decision_outcomes_decision_id",
                        "decision_outcomes", ["decision_id"])
        op.create_index("ix_decision_outcomes_tenant_id",
                        "decision_outcomes", ["tenant_id"])
        op.create_index("ix_decision_outcomes_tenant_settle",
                        "decision_outcomes", ["tenant_id", "settle_at"])

    # ---- N4: agent_trajectories ----
    if not _has_table(bind, "agent_trajectories"):
        op.create_table(
            "agent_trajectories",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(8), nullable=False,
                      server_default="prod"),
            sa.Column("decision_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("run_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("agent_type", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("model", sa.String(64), nullable=False,
                      server_default=""),
            sa.Column("turns", sa.JSON(), nullable=True),
            sa.Column("outcome_verdict", sa.String(16), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_agent_trajectories_tenant_id",
                        "agent_trajectories", ["tenant_id"])
        op.create_index("ix_agent_trajectories_decision_id",
                        "agent_trajectories", ["decision_id"])
        op.create_index("ix_agent_trajectories_run_id",
                        "agent_trajectories", ["run_id"])
        op.create_index("ix_agent_trajectories_created_at",
                        "agent_trajectories", ["created_at"])
        op.create_index("ix_agent_trajectories_tenant_env",
                        "agent_trajectories", ["tenant_id", "env"])

    # ---- N3: eval_cases（驳回样本自动捕获，batch0-plan.md §3）----
    if not _has_table(bind, "eval_cases"):
        op.create_table(
            "eval_cases",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False),
            sa.Column("env", sa.String(8), nullable=False,
                      server_default="prod"),
            sa.Column("domain", sa.String(32), nullable=False,
                      server_default=""),
            sa.Column("tags", sa.JSON(), nullable=True),
            sa.Column("input_snapshot", sa.JSON(), nullable=True),
            sa.Column("decision_id", sa.String(36), nullable=False,
                      server_default=""),
            sa.Column("rejected_reason", sa.Text(), nullable=False,
                      server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
        )
        op.create_index("ix_eval_cases_tenant_id", "eval_cases",
                        ["tenant_id"])
        op.create_index("ix_eval_cases_tenant_domain", "eval_cases",
                        ["tenant_id", "domain"])
        op.create_index("ix_eval_cases_decision_id", "eval_cases",
                        ["decision_id"])
        op.create_index("ix_eval_cases_created_at", "eval_cases",
                        ["created_at"])

    # 新表 + 新字段补租户 RLS（幂等，与 0027 / 0076 / 0077 同一套路）
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    for t in ("eval_cases", "agent_trajectories", "decision_outcomes",
              "agent_decisions", "shop_sessions"):
        if _has_table(bind, t):
            op.drop_table(t)
    if "ix_shop_funnel_tenant_env_created" in {
            i["name"] for i in inspect(bind).get_indexes("shop_funnel_events")}:
        op.drop_index("ix_shop_funnel_tenant_env_created",
                      table_name="shop_funnel_events")
    for col, _length in _FUNNEL_STR_COLUMNS:
        if _has_column(bind, "shop_funnel_events", col):
            op.drop_column("shop_funnel_events", col)
    if _has_column(bind, "shop_funnel_events", "env"):
        op.drop_column("shop_funnel_events", "env")
