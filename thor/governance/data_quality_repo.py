"""3I4 质量事实仓：规则、运行结果、告警的唯一持久化入口。"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from thor.data.analytics.data_quality import DQRule, QualityResult, default_rules
from thor.domain.data_quality_models import DataQualityAlert, DataQualityRule, DataQualityRun
from thor.domain.models import now, uid


def _json(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(k): _json(v) for k, v in value.items()}
    if isinstance(value, (tuple, list)):
        return [_json(v) for v in value]
    return value


def _public_rule(row: DataQualityRule) -> dict[str, Any]:
    return {"id": row.id, "tenant_id": row.tenant_id, "rule_id": row.rule_id,
            "table": row.table_name, "kind": row.rule_type,
            "threshold": row.threshold, "severity": row.severity,
            "description": row.description, "enabled": row.enabled}


async def seed_core_rules(db: AsyncSession, *, tenant_id: str = "") -> int:
    """幂等补齐核心 ODS/DWS/fact 表四类规则。"""
    wanted = default_rules()
    existing = set((await db.scalars(select(DataQualityRule.rule_id).where(
        DataQualityRule.tenant_id == tenant_id))).all())
    added = 0
    for rule in wanted:
        if rule.rule_id in existing:
            continue
        db.add(DataQualityRule(id=f"dq-{tenant_id or 'global'}-{rule.rule_id}",
                               tenant_id=tenant_id, rule_id=rule.rule_id,
                               table_name=rule.table, rule_type=str(rule.kind),
                               threshold=rule.threshold, severity=str(rule.severity),
                               description=rule.description, enabled=rule.enabled))
        added += 1
    if added:
        await db.flush()
    return added


async def list_rules(db: AsyncSession, *, tenant_id: str = "") -> list[DataQualityRule]:
    await seed_core_rules(db, tenant_id="")
    rows = (await db.scalars(select(DataQualityRule).where(or_(
        DataQualityRule.tenant_id == "", DataQualityRule.tenant_id == tenant_id))
        .order_by(DataQualityRule.table_name, DataQualityRule.rule_id))).all()
    # Tenant overrides replace the global rule with the same identity; returning
    # both would create duplicate checks and violate alert idempotency.
    merged: dict[str, DataQualityRule] = {}
    for row in rows:
        if row.rule_id not in merged or row.tenant_id == tenant_id:
            merged[row.rule_id] = row
    return list(merged.values())


async def upsert_rule(db: AsyncSession, rule: DQRule, *, tenant_id: str = "") -> DataQualityRule:
    row = await db.scalar(select(DataQualityRule).where(
        DataQualityRule.tenant_id == tenant_id,
        DataQualityRule.rule_id == rule.rule_id))
    if row is None:
        row = DataQualityRule(id=uid(), tenant_id=tenant_id, rule_id=rule.rule_id)
        db.add(row)
    row.table_name, row.rule_type = rule.table, str(rule.kind)
    row.threshold, row.severity = rule.threshold, str(rule.severity)
    row.description, row.enabled = rule.description, rule.enabled
    await db.flush()
    return row


async def persist_result(db: AsyncSession, result: QualityResult, *, tenant_id: str = "",
                         observations: dict[str, Any] | None = None) -> DataQualityRun:
    run = DataQualityRun(tenant_id=tenant_id, table_name=result.table, score=result.score,
                         status=result.status, observations=_json(observations or {}),
                         checks=_json([c.__dict__ for c in result.checks]),
                         checked_at=result.checked_at.replace(tzinfo=None))
    db.add(run)
    await db.flush()
    for alert in result.alerts:
        db.add(DataQualityAlert(run_id=run.id, tenant_id=tenant_id,
                                table_name=result.table, rule_id=str(alert["rule_id"]),
                                severity=str(alert["severity"]), message=str(alert["message"])))
    await db.flush()
    return run


async def latest_runs(db: AsyncSession, *, tenant_id: str = "", table: str | None = None,
                      limit: int = 100) -> list[DataQualityRun]:
    stmt = select(DataQualityRun).where(DataQualityRun.tenant_id == tenant_id)
    if table:
        stmt = stmt.where(DataQualityRun.table_name == table)
    rows = (await db.scalars(stmt.order_by(DataQualityRun.checked_at.desc()).limit(max(1, min(limit, 500))))).all()
    seen: set[str] = set()
    output: list[DataQualityRun] = []
    for row in rows:
        if row.table_name in seen:
            continue
        seen.add(row.table_name)
        output.append(row)
    return output


async def trend(db: AsyncSession, *, tenant_id: str = "", table: str,
                days: int = 30, limit: int = 500) -> list[DataQualityRun]:
    cutoff = datetime.utcnow() - timedelta(days=max(1, min(days, 365)))
    rows = (await db.scalars(select(DataQualityRun).where(
        DataQualityRun.tenant_id == tenant_id, DataQualityRun.table_name == table,
        DataQualityRun.checked_at >= cutoff).order_by(DataQualityRun.checked_at.asc()).limit(limit))).all()
    return list(rows)


async def alerts(db: AsyncSession, *, tenant_id: str = "", table: str | None = None,
                 limit: int = 100) -> list[DataQualityAlert]:
    stmt = select(DataQualityAlert).where(DataQualityAlert.tenant_id == tenant_id,
                                          DataQualityAlert.status == "open")
    if table:
        stmt = stmt.where(DataQualityAlert.table_name == table)
    rows = (await db.scalars(stmt.order_by(DataQualityAlert.created_at.desc()).limit(max(1, min(limit, 500))))).all()
    return list(rows)
