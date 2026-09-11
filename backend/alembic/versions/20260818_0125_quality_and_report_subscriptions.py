"""3I4 持久化 DQ 事实 + 3I6-2 报表订阅。"""
from typing import Sequence, Union
from datetime import datetime
import uuid

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor.data.analytics.data_quality import default_rules
from thor_platform.db import RLS_SQL

revision: str = "0125"
down_revision: Union[str, None] = "0121"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()
    if not _has("data_quality_rules"):
        op.create_table(
            "data_quality_rules",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, server_default="", index=True),
            sa.Column("rule_id", sa.String(128), nullable=False),
            sa.Column("table_name", sa.String(128), nullable=False, index=True),
            sa.Column("rule_type", sa.String(24), nullable=False),
            sa.Column("threshold", sa.Float(), nullable=False, server_default="0"),
            sa.Column("severity", sa.String(16), nullable=False, server_default="critical"),
            sa.Column("description", sa.Text(), nullable=False, server_default=""),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint("tenant_id", "rule_id", name="uq_dq_rules_tenant_rule"),
        )
    if not _has("data_quality_runs"):
        op.create_table(
            "data_quality_runs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, server_default="", index=True),
            sa.Column("table_name", sa.String(128), nullable=False, index=True),
            sa.Column("score", sa.Float(), nullable=False, server_default="100"),
            sa.Column("status", sa.String(16), nullable=False, server_default="healthy", index=True),
            sa.Column("observations", sa.JSON(), nullable=False),
            sa.Column("checks", sa.JSON(), nullable=False),
            sa.Column("checked_at", sa.DateTime(), nullable=False, index=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
        )
    if not _has("data_quality_alerts"):
        op.create_table(
            "data_quality_alerts",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("run_id", sa.String(36), nullable=False, index=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, server_default="", index=True),
            sa.Column("table_name", sa.String(128), nullable=False, index=True),
            sa.Column("rule_id", sa.String(128), nullable=False),
            sa.Column("severity", sa.String(16), nullable=False, server_default="critical"),
            sa.Column("message", sa.Text(), nullable=False, server_default=""),
            sa.Column("status", sa.String(16), nullable=False, server_default="open", index=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP"), index=True),
            sa.Column("acknowledged_at", sa.DateTime(), nullable=True),
            sa.UniqueConstraint("run_id", "rule_id", name="uq_dq_alerts_run_rule"),
        )
    if not _has("report_subscriptions"):
        op.create_table(
            "report_subscriptions",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("user_id", sa.String(36), nullable=False, index=True),
            sa.Column("report_type", sa.String(48), nullable=False, index=True),
            sa.Column("channel", sa.String(24), nullable=False),
            sa.Column("schedule", sa.String(64), nullable=False, server_default="daily"),
            sa.Column("parameters", sa.JSON(), nullable=False),
            sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true(), index=True),
            sa.Column("idempotency_key", sa.String(128), nullable=False),
            sa.Column("last_sent_at", sa.DateTime(), nullable=True),
            sa.Column("created_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.Column("updated_at", sa.DateTime(), nullable=False, server_default=sa.text("CURRENT_TIMESTAMP")),
            sa.UniqueConstraint("tenant_id", "idempotency_key", name="uq_report_subscriptions_tenant_idem"),
            sa.UniqueConstraint("tenant_id", "user_id", "report_type", "channel", name="uq_report_subscriptions_target"),
        )
    # Seed is repeated safely by the repository too; migration seed makes a fresh
    # deployment immediately discoverable before the first scheduler/API tick.
    rules = default_rules()
    now = datetime.utcnow()
    existing = {r[0] for r in bind.execute(text(
        "SELECT rule_id FROM data_quality_rules WHERE tenant_id = ''"))
        .fetchall()}
    # ``id`` is a UUID-shaped String(36) in the model/table.  Do not use the
    # human-readable rule key here: ``dq-global-<table>.<kind>`` exceeds 36
    # characters for most of the seeded rules and makes a fresh PostgreSQL
    # migration fail during the seed insert.
    rows = [{"id": str(uuid.uuid5(uuid.NAMESPACE_URL, f"map:data-quality:{r.rule_id}")), "tenant_id": "", "rule_id": r.rule_id,
             "table_name": r.table, "rule_type": str(r.kind), "threshold": r.threshold,
             "severity": str(r.severity), "description": r.description, "enabled": r.enabled,
             "created_at": now, "updated_at": now} for r in rules if r.rule_id not in existing]
    if rows:
        dq_table = sa.table(
            "data_quality_rules",
            sa.column("id", sa.String()), sa.column("tenant_id", sa.String()),
            sa.column("rule_id", sa.String()), sa.column("table_name", sa.String()),
            sa.column("rule_type", sa.String()), sa.column("threshold", sa.Float()),
            sa.column("severity", sa.String()), sa.column("description", sa.Text()),
            sa.column("enabled", sa.Boolean()), sa.column("created_at", sa.DateTime()),
            sa.column("updated_at", sa.DateTime()))
        op.bulk_insert(dq_table, rows)
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    for name in ("report_subscriptions", "data_quality_alerts", "data_quality_runs", "data_quality_rules"):
        if _has(name):
            op.drop_table(name)
