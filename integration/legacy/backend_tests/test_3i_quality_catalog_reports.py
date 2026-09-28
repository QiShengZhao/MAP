"""3I4–3I6 契约测试：规则判定、目录聚合、标准报表统一消费 Data API。"""
from datetime import datetime, timezone, timedelta

import pytest

from thor.data.analytics.data_catalog import DataCatalog
from thor.data.analytics.data_quality import (DQRule, RuleType, Severity,
                                        run_quality_checks, quality_score)
from thor.data.analytics.reports import InMemoryDataAPI, ReportService
from thor.governance.data_quality_repo import (latest_runs, persist_result,
                                          seed_core_rules)
from thor.governance.report_subscription_repo import create_idempotent


def test_quality_engine_covers_four_rule_types_and_alerts():
    now = datetime(2026, 1, 2, tzinfo=timezone.utc)
    rules = (
        DQRule("fresh", "dws", RuleType.FRESHNESS, 60, Severity.WARNING),
        DQRule("complete", "dws", RuleType.COMPLETENESS, .99),
        DQRule("consistent", "dws", RuleType.CONSISTENCY, .01),
        DQRule("unique", "dws", RuleType.UNIQUENESS, 0),
    )
    result = run_quality_checks("dws", {
        "last_loaded_at": now - timedelta(seconds=30),
        "source_rows": 100, "target_rows": 100,
        "source_total": 1000, "target_total": 1000,
        "duplicate_count": 0,
    }, rules, now=now)
    assert result.status == "healthy"
    assert result.score == 100
    assert not result.alerts

    bad = run_quality_checks("dws", {
        "last_loaded_at": now - timedelta(seconds=120),
        "source_rows": 100, "target_rows": 80,
        "source_total": 1000, "target_total": 900,
        "duplicate_count": 2,
    }, rules, now=now)
    assert bad.status == "critical"
    assert len(bad.alerts) == 4
    assert 0 <= quality_score(bad.checks) < 100


def test_catalog_is_read_only_aggregate_with_quality_and_lineage():
    catalog = DataCatalog(
        metrics=[{"id": "m1", "name": "gmv", "business_definition": "成交总额", "dimensions": ["day"]}],
        tables=[{"name": "dws_tenant_daily", "description": "日聚合"}],
        lineage=[{"src_id": "dws_tenant_daily", "dst_id": "gmv", "edge_type": "table_to_metric"}],
        quality=[{"table": "dws_tenant_daily", "score": 97, "status": "warning"}],
    )
    assert catalog.search("成交") == [catalog.get("m1")]
    table = catalog.get("dws_tenant_daily")
    assert table and table.quality_score == 97
    assert catalog.lineage_for("gmv")[0]["edge_type"] == "table_to_metric"


@pytest.mark.asyncio
async def test_standard_reports_call_data_api_and_calculate_funnel_rates():
    seen = []

    class API(InMemoryDataAPI):
        def query(self, metric, **kwargs):
            seen.append((metric, kwargs["tenant_id"], kwargs["dimensions"]))
            return {"gmv": 1200, "gross_profit": 300, "order_count": 12,
                    "refund_rate": .05, "funnel_exposure": 100,
                    "funnel_click": 40, "funnel_add_to_cart": 20,
                    "funnel_checkout": 10, "inventory_turnover_days": 4.5,
                    "stagnant_inventory": 2, "inventory_available": 80}.get(metric, 0)

    service = ReportService(API({}))
    daily = await service.daily("tenant-a", date_from="2026-01-01", date_to="2026-01-01")
    assert daily["gmv_cents"] == 1200 and daily["order_count"] == 12
    funnel = await service.funnel("tenant-a")
    assert [s["count"] for s in funnel["stages"][:3]] == [100, 40, 20]
    assert funnel["stages"][1]["conversion_rate"] == .4
    turnover = await service.inventory_turnover("tenant-a")
    assert turnover["turnover_days"] == 4.5 and turnover["stale_warning"]
    assert seen and all(row[1] == "tenant-a" for row in seen)


@pytest.mark.asyncio
async def test_bad_data_alert_is_persisted_and_survives_new_session(db_engine):
    from sqlalchemy.ext.asyncio import async_sessionmaker

    from thor.data.analytics.data_quality import default_rules
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    now = datetime(2026, 1, 2, tzinfo=timezone.utc)
    rules = tuple(r for r in default_rules() if r.table == "dws_tenant_daily")
    result = run_quality_checks("dws_tenant_daily", {
        "last_loaded_at": now - timedelta(days=3), "source_rows": 100,
        "target_rows": 50, "source_total": 1000, "target_total": 500,
        "duplicate_count": 4,
    }, rules, now=now)
    assert result.alerts
    async with factory() as session:
        await seed_core_rules(session)
        row = await persist_result(session, result, tenant_id="tenant-persisted",
                                   observations={"target_rows": 50})
        await session.commit()
        run_id = row.id
    # A fresh session is the restart boundary: no process-local QualityStore read.
    async with factory() as session:
        rows = await latest_runs(session, tenant_id="tenant-persisted")
        assert rows[0].id == run_id
        assert rows[0].status == "critical"
        assert rows[0].checks


@pytest.mark.asyncio
async def test_report_subscription_is_idempotent_for_replay(db_session):
    first, created = await create_idempotent(
        db_session, tenant_id="t-sub", user_id="u1", report_type="merchant_daily",
        channel="email", schedule="daily", parameters={"recipient": "a@example.com"},
        idempotency_key="request-1")
    await db_session.commit()
    replay, replay_created = await create_idempotent(
        db_session, tenant_id="t-sub", user_id="u1", report_type="merchant_daily",
        channel="email", schedule="daily", parameters={"recipient": "a@example.com"},
        idempotency_key="request-1")
    assert created is True and replay_created is False
    assert replay.id == first.id


@pytest.mark.asyncio
async def test_quality_alert_uses_e1_notification_outbox(monkeypatch):
    from thor.platform.api import routes_data_platform

    calls = []

    async def fake_enqueue(**kwargs):
        calls.append(kwargs)
        return [{"id": "n-1"}]

    from thor.platform.infra.erp_notification_client import erp_notification_client
    monkeypatch.setattr(erp_notification_client, "enqueue", fake_enqueue)
    await routes_data_platform._enqueue_quality_alerts(
        "tenant-a", "run-1", ({"table": "dws", "rule_id": "r1",
                                          "severity": "critical", "message": "bad"},),
        recipient="ops@example.com")
    assert calls[0]["idempotency_key"] == "dq:run-1:r1"
    assert calls[0]["payload"]["kind"] == "data_quality"


def test_quality_and_subscription_jobs_are_registered():
    from thor.scheduling import registry
    import thor.data.analytics.data_quality_job  # noqa: F401
    import thor.data.analytics.report_subscription_job  # noqa: F401

    assert "data_quality_tick" in registry.tick_job_names()
    assert "report_subscription_tick" in registry.tick_job_names()
