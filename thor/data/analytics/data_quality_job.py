"""3I4 常态 DQ 调度器，接入统一 scheduler/job registry。"""
from __future__ import annotations

import asyncio
import inspect
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from sqlalchemy import select

from thor.data.analytics.data_quality import DQRule, run_quality_checks
from thor.domain.models import Tenant
from thor_platform import db as db_mod
from thor.governance.data_quality_repo import list_rules, persist_result, seed_core_rules
from thor_platform.db_bindings import PLATFORM
from thor.scheduling import registry

log = logging.getLogger("data-quality-job")
ObservationProvider = Callable[..., Any]
_provider: ObservationProvider | None = None


def set_observation_provider(provider: ObservationProvider | None) -> None:
    """注入 DWS/Doris 观测适配器；None 表示没有新快照时跳过本轮。"""
    global _provider
    _provider = provider


async def _observe(tenant_id: str, table: str) -> dict[str, Any] | None:
    if _provider is None:
        return None
    value = _provider(tenant_id=tenant_id, table=table)
    return await value if inspect.isawaitable(value) else value


async def _notify(tenant_id: str, run_id: str, alerts: tuple[dict[str, Any], ...]) -> None:
    if not tenant_id or not alerts:
        return
    try:
        from thor.platform.infra.erp_notification_client import erp_notification_client
    except ImportError:
        log.warning("erp_notification_client unavailable; skipping DQ alert dispatch")
        return
    for alert in alerts:
        await erp_notification_client.enqueue(
            tenant_id=tenant_id,
            subject=f"数据质量告警 · {alert['table']}", body=alert["message"],
            idempotency_key=f"dq:{run_id}:{alert['rule_id']}",
            payload={"kind": "data_quality", "run_id": run_id, **alert})


async def run_quality_tick(db=None) -> int:
    """检查所有租户的首批核心表；返回持久化运行数。"""
    owns = db is None
    context = db_mod.session_for(PLATFORM) if owns else None
    if owns:
        db = await context.__aenter__()
    try:
        await seed_core_rules(db)
        tenants = list((await db.scalars(select(Tenant.id))).all())
        # 单租户安装/测试没有 tenant 行时仍保留 global 运行能力。
        tenant_ids = tenants or [""]
        rules_rows = await list_rules(db)
        rules_by_table: dict[str, tuple[DQRule, ...]] = {}
        for row in rules_rows:
            rules_by_table.setdefault(row.table_name, tuple())
            rules_by_table[row.table_name] += (DQRule(
                rule_id=row.rule_id, table=row.table_name, kind=row.rule_type,
                threshold=row.threshold, severity=row.severity,
                description=row.description, enabled=row.enabled),)
        runs = 0
        for tenant_id in tenant_ids:
            for table, rules in rules_by_table.items():
                observations = await _observe(tenant_id, table)
                if observations is None:
                    continue
                result = run_quality_checks(table, observations, rules)
                run = await persist_result(db, result, tenant_id=tenant_id,
                                           observations=observations)
                await db.commit()
                await _notify(tenant_id, run.id, result.alerts)
                runs += 1
        return runs
    finally:
        if owns:
            await context.__aexit__(None, None, None)


async def data_quality_tick() -> None:
    try:
        count = await run_quality_tick()
        if count:
            log.info("persisted %d data quality runs", count)
    except Exception:  # noqa: BLE001
        log.exception("data quality tick failed")


registry.register(registry.Job("data_quality_tick", data_quality_tick, kind="tick"))
