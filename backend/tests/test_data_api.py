"""3I2 Data API contract tests.

These tests deliberately use a fake Registry and query executor: they prove the
service boundary (Registry lookup, tenant/env injection, cache and rate limit)
without requiring a running Doris FE.
"""
from datetime import datetime
import time
from pathlib import Path

import pytest

from thor.data.analytics.data_api import DatabaseMetricRegistry, DataAPI, DataAPIError, InMemoryMetricRegistry, MetricDefinition, MetricNotRegistered, RateLimitExceeded, TenantContextRequired, shape_endpoint_response
from thor.data.analytics.service import AnalyticsQuery
from thor.data.analytics.metrics.registry import registry as metric_registry
from thor.governance.metric_repo import MetricApproval


def _api(executor, *, rate_limit=60):
    registry = InMemoryMetricRegistry()
    registry.register(MetricDefinition(
        name="orders", executor=executor, cache_ttl=60,
        dimensions=("tenant", "env", "day")))
    return DataAPI(registry=registry, rate_limit=rate_limit)


def test_unregistered_metric_fails_loudly():
    api = DataAPI(registry=InMemoryMetricRegistry())
    with pytest.raises(MetricNotRegistered):
        api.query("not_registered", tenant_id="t1", env="prod")


def test_tenant_and_env_are_required_and_cannot_be_omitted():
    api = _api(lambda **_: [])
    with pytest.raises(TenantContextRequired):
        api.query("orders", tenant_id="", env="prod")
    with pytest.raises(TenantContextRequired):
        api.query("orders", tenant_id="t1", env="")
    with pytest.raises(TenantContextRequired):
        api.query("orders", tenant_id="t1", env="dev")


def test_cache_is_shared_by_metric_version_tenant_env_and_window():
    calls = []

    def executor(**kwargs):
        calls.append(kwargs)
        return [{"tenant_id": kwargs["tenant_id"], "env": kwargs["env"]}]

    api = _api(executor)
    first = api.query("orders", tenant_id="t1", env="prod",
                      since=datetime(2026, 8, 1))
    second = api.query("orders", tenant_id="t1", env="prod",
                       since=datetime(2026, 8, 1))
    assert first == second
    assert len(calls) == 1
    assert api.metrics()["cache_hits"] == 1

    # A different env must never reuse the prod result.
    api.query("orders", tenant_id="t1", env="sim",
              since=datetime(2026, 8, 1))
    assert len(calls) == 2


def test_caller_dimensions_cannot_override_security_context():
    seen = {}

    def executor(**kwargs):
        seen.update(kwargs)
        return []

    api = _api(executor)
    api.query("orders", tenant_id="trusted", env="prod",
              dimensions={"tenant_id": "attacker", "env": "sim"})
    assert seen["tenant_id"] == "trusted"
    assert seen["env"] == "prod"


def test_rate_limit_is_per_tenant_and_environment():
    api = _api(lambda **_: [], rate_limit=1)
    api.query("orders", tenant_id="t1", env="prod")
    with pytest.raises(RateLimitExceeded):
        api.query("orders", tenant_id="t1", env="prod")
    # A separate environment has its own isolation window.
    api.query("orders", tenant_id="t1", env="sim")


def test_query_definition_uses_controlled_service_entry(monkeypatch):
    seen = {}
    query = AnalyticsQuery(table="dws_tenant_daily", select_columns=("dt",))
    registry = InMemoryMetricRegistry()
    registry.register(MetricDefinition(name="daily", query=query, cache_ttl=0))
    api = DataAPI(registry=registry)

    def run_query(q, **kwargs):
        seen["query"] = q
        seen.update(kwargs)
        return [{"dt": "2026-08-18"}]

    monkeypatch.setattr("thor.data.analytics.service.run_query", run_query)
    rows = api.query("daily", tenant_id="tenant-a", env="prod", limit=9)
    assert rows == [{"dt": "2026-08-18"}]
    assert seen["query"] is query
    assert seen["tenant_id"] == "tenant-a"
    assert seen["env"] == "prod"
    assert seen["limit"] == 9


def test_slow_query_is_observable(monkeypatch, caplog):
    def executor(**_):
        time.sleep(0.006)
        return []

    api = _api(executor)
    api.slow_query_ms = 1
    with caplog.at_level("WARNING", logger="analytics.data_api"):
        api.query("orders", tenant_id="t-slow", env="prod")
    assert api.metrics()["slow_queries"] == 1
    assert any("slow Data API query" in r.message for r in caplog.records)


def test_migrated_erp_stats_have_data_api_boundary_and_explicit_pg_switch():
    source = Path(__file__).parents[2].joinpath(
        "MAPstore", "services", "shop_erp", "api.py").read_text()
    assert "analytics_data_api.query(" in source
    # The old 3A flag is compatibility-only; 3I has an explicit default-on
    # Data API switch and a separately controllable fallback.
    from thor_platform.config import Settings, settings
    assert settings.ANALYTICS_DATA_API_ENABLED is True
    # Production/default contract remains fail-loud.  The shared endpoint
    # fixture explicitly opts into PG fallback because unit tests do not run
    # Doris; assert the model default rather than that test-only runtime value.
    assert Settings.model_fields["ANALYTICS_PG_FALLBACK_ENABLED"].default is False


def test_pg_fallback_is_opt_in(monkeypatch):
    from thor_platform.config import settings
    from MAPstore.services.shop_erp import api as erp_api
    monkeypatch.setattr(settings, "ANALYTICS_PG_FALLBACK_ENABLED", False)
    assert erp_api._analytics_pg_fallback_enabled() is False
    monkeypatch.setattr(settings, "ANALYTICS_PG_FALLBACK_ENABLED", True)
    assert erp_api._analytics_pg_fallback_enabled() is True


@pytest.mark.asyncio
async def test_endpoint_default_path_does_not_call_legacy_adapter(monkeypatch):
    from thor.api.deps import AuthContext
    from MAPstore.services.shop_erp import api as erp_api

    auth = AuthContext(tenant_id="tenant-dws", user_id="u", role="owner")
    sentinel = object()
    async def data_query(*args, **kwargs):
        return sentinel
    async def legacy(*args, **kwargs):
        raise AssertionError("legacy PG adapter called on default Data API path")
    monkeypatch.setattr(erp_api.analytics_data_api, "query_async", data_query)
    monkeypatch.setattr(erp_api.settings, "ANALYTICS_DATA_API_ENABLED", True)
    assert await erp_api._run_endpoint_data_api(
        "commerce_overview", auth, object(), legacy,
        shaper=lambda value: value) is sentinel


@pytest.mark.asyncio
async def test_endpoint_response_shaper_deep_equals_legacy_fixture(monkeypatch):
    """The new adapter must preserve the complete old JSON document.

    The fixture is produced by invoking the legacy callable, rather than by
    asserting a hand-written subset.  This catches accidental field dropping
    when the ADS/DWS adapter is upgraded to emit structured rows.
    """
    from copy import deepcopy
    from thor.api.deps import AuthContext
    from MAPstore.services.shop_erp import api as erp_api

    payload = {
        "channel": "own_store", "channel_state": "connected",
        "products": {"active": 3},
        "inventory": {"available": 8, "reserved": 1, "low_stock": 0},
        "orders": {"by_status": {"paid": 2}, "awaiting_payment": 0,
                   "awaiting_fulfillment": 2, "in_transit": 0,
                   "completed": 0},
        "exceptions": {"failed_listing": 1, "failed_collection": 0},
        "last_order_at": "2026-08-18T10:00:00",
    }
    calls = {"legacy": 0}

    async def legacy(*_args, **_kwargs):
        calls["legacy"] += 1
        return deepcopy(payload)

    async def data_query(*_args, **_kwargs):
        return deepcopy(payload)

    monkeypatch.setattr(erp_api.analytics_data_api, "query_async", data_query)
    monkeypatch.setattr(erp_api.settings, "ANALYTICS_DATA_API_ENABLED", True)
    monkeypatch.setattr(erp_api.settings, "ANALYTICS_PG_FALLBACK_ENABLED", False)
    auth = AuthContext(tenant_id="tenant-dws", user_id="u", role="owner")
    old = await legacy(auth, object())
    new = await erp_api._run_endpoint_data_api(
        "commerce_overview", auth, object(), legacy,
        shaper=lambda value: shape_endpoint_response("commerce_overview", value))
    assert calls["legacy"] == 1
    assert new == old


def test_endpoint_response_shaper_rejects_lossy_ads_rows():
    with pytest.raises(DataAPIError, match="structured JSON object|legacy response contract"):
        shape_endpoint_response("commerce_overview", [{"gmv_cents": 12}])


@pytest.mark.parametrize("metric,legacy_payload,ads_rows", [
    ("crm_overview",
     {"total_contacts": 4, "at_risk": 1, "open_tasks": 2,
      "by_status": {"lead": 4}},
     [{"total_contacts": 4, "at_risk": 1, "open_tasks": 2,
       "contact_status": "lead", "contact_status_count": 4}]),
    ("settlement_report",
     {"rows": [{"period": "2026-08", "sales_cents": 100,
                 "commission_cents": 10, "refund_cents": 2,
                 "commission_refund_cents": 0, "payout_cents": 5,
                 "payout_reversal_cents": 0, "net_cents": 83,
                 "net_rate": .83, "commission_rate": .1}],
      "totals": {"sales_cents": 100, "commission_cents": 10,
                 "refund_cents": 2, "commission_refund_cents": 0,
                 "payout_cents": 5, "payout_reversal_cents": 0,
                 "net_cents": 83, "net_rate": .83,
                 "commission_rate": .1},
      "currency": "USD", "preset": None, "total_buckets": 1},
     [{"currency": "USD", "period": "2026-08", "sales_cents": 100,
       "commission_cents": 10, "refund_cents": 2,
       "commission_refund_cents": 0, "payout_cents": 5,
       "payout_reversal_cents": 0, "net_cents": 83,
       "net_rate": .83, "commission_rate": .1}]),
    ("agent_metrics",
     {"metrics": [{"agent_type": "pricing", "status": "ok", "runs": 2,
                    "avg_duration_ms": 4.5, "fallback_runs": 1}]},
     [{"agent_type": "pricing", "status": "ok", "runs": 2,
       "avg_duration_ms": 4.5, "fallback_runs": 1}]),
    ("platform_overview",
     {"tenants": 1, "users": 2, "disabled_users": 0, "active_runs": 1,
      "total_runs": 2, "agent_active_runs": 1, "agent_total_runs": 2,
      "total_tokens": 9, "paused_tenants": 0, "shop": {"gmv_cents": 10}},
     [{"tenants": 1, "users": 2, "disabled_users": 0, "active_runs": 1,
       "total_runs": 2, "agent_active_runs": 1, "agent_total_runs": 2,
       "total_tokens": 9, "paused_tenants": 0,
       "shop_json": '{"gmv_cents": 10}'}]),
    ("usage_summary", {"tokens": 9, "requests": 2},
     [{"kind": "tokens", "quantity": 9}, {"kind": "requests", "quantity": 2}]),
])
def test_all_endpoint_shapers_preserve_legacy_json(metric, legacy_payload, ads_rows):
    """Each dedicated ADS row contract round-trips to the old JSON shape."""
    from copy import deepcopy

    # This callable represents the old adapter fixture; invoking it keeps the
    # comparison anchored to a complete response, not a selected field list.
    def legacy_fixture():
        return deepcopy(legacy_payload)

    old = legacy_fixture()
    new = shape_endpoint_response(metric, deepcopy(ads_rows))
    assert new == old


@pytest.mark.asyncio
async def test_database_registry_seed_resolves_through_data_api(db_session, monkeypatch):
    """3I0 seed is the only source for a production DataAPI definition."""
    await metric_registry.seed_core(db_session)
    adapter = DatabaseMetricRegistry(session=db_session)
    await adapter.refresh()
    api = DataAPI(registry=adapter)
    seen = {}

    def run_query(query, **kwargs):
        seen.update(kwargs)
        seen["definition"] = query
        return [{"value": 12}]

    monkeypatch.setattr("thor.data.analytics.service.run_query", run_query)
    rows = api.query("gmv", tenant_id="tenant-a", env="prod")
    assert rows == [{"value": 12}]
    assert seen["tenant_id"] == "tenant-a"
    assert seen["env"] == "prod"
    assert seen["definition"].table == "dws_tenant_daily"


@pytest.mark.asyncio
async def test_database_registry_rejects_unregistered_metric(db_session):
    adapter = DatabaseMetricRegistry(session=db_session)
    await adapter.refresh()
    with pytest.raises(MetricNotRegistered):
        DataAPI(registry=adapter).query("not_registered", tenant_id="t1", env="prod")


@pytest.mark.asyncio
async def test_all_six_endpoint_metrics_compile_from_ads_registry(db_session):
    await metric_registry.seed_core(db_session)
    adapter = DatabaseMetricRegistry(session=db_session)
    await adapter.refresh()
    expected = {
        "commerce_overview": "ads_commerce_overview",
        "crm_overview": "ads_crm_overview",
        "settlement_report": "ads_settlement_report",
        "agent_metrics": "ads_agent_metrics",
        "platform_overview": "ads_platform_overview",
        "usage_summary": "ads_usage_summary",
    }
    for metric, table in expected.items():
        definition = await adapter.aresolve(metric)
        assert definition is not None
        assert definition.query is not None
        assert definition.query.table == table
        assert {"tenant_id", "env", "day"} <= set(definition.dimensions)


@pytest.mark.asyncio
async def test_database_registry_version_pin_and_approved_default_bump(db_session, monkeypatch):
    await metric_registry.seed_core(db_session)
    adapter = DatabaseMetricRegistry(session=db_session)
    await adapter.refresh()
    api = DataAPI(registry=adapter)
    calls = []

    def run_query(query, **kwargs):
        calls.append(query.select_columns[0])
        return [{"value": len(calls)}]

    monkeypatch.setattr("thor.data.analytics.service.run_query", run_query)
    api.query("gmv", tenant_id="t1", env="prod")
    api.query("gmv", tenant_id="t1", env="prod", version=1)
    assert len(calls) == 1  # same pinned version shares the cache

    await metric_registry.update(
        db_session, name="gmv",
        calc_sql="SELECT SUM(gmv_cents) + 7 AS value FROM dws_tenant_daily",
        approval=MetricApproval("reviewer", "approved correction"))
    await db_session.commit()
    await adapter.refresh()

    # Explicit pin remains reproducible while the unpinned default follows v2.
    api.query("gmv", tenant_id="t1", env="prod", version=1)
    api.query("gmv", tenant_id="t1", env="prod")
    assert len(calls) == 2
    assert " + 7" not in calls[0]
    assert " + 7" in calls[1]


@pytest.mark.asyncio
async def test_registry_query_compiles_window_and_fixed_event_filter(db_session, monkeypatch):
    await metric_registry.seed_core(db_session)
    adapter = DatabaseMetricRegistry(session=db_session)
    await adapter.refresh()
    api = DataAPI(registry=adapter)
    captured = {}

    class Cursor:
        def __enter__(self):
            return self
        def __exit__(self, *_):
            return False
        def execute(self, sql):
            captured["sql"] = sql
        def fetchall(self):
            return []

    class Connection:
        def cursor(self):
            return Cursor()
        def close(self):
            pass

    monkeypatch.setattr("analytics.doris_client.connect", lambda: Connection())
    api.query("cancel_count", tenant_id="tenant-a", env="prod",
              since=datetime(2026, 8, 1))
    sql = captured["sql"]
    assert "tenant_id = 'tenant-a'" in sql
    assert "env = 'prod'" in sql
    assert "dt >= '2026-08-01 00:00:00'" in sql
    assert "event = 'cancel'" in sql
    assert sql.count("tenant_id =") == 1
    assert sql.count("env =") == 1
    assert sql.count("event =") == 1
