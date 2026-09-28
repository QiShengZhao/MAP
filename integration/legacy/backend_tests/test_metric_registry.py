"""3I0 Metric Registry contract tests (RED/GREEN evidence)."""
import pytest

from thor.domain import metric_models  # noqa: F401
from thor.governance import metric_repo as repo
from thor.data.analytics.metrics.registry import CORE_METRICS, registry


pytestmark = pytest.mark.asyncio


async def test_registration_persists_v1_snapshot(db_session):
    row = await registry.register(
        db_session, name="gmv", display_name="GMV",
        business_definition="gross merchandise value",
        calc_sql="SELECT SUM(gmv_cents) FROM dws_tenant_daily",
        dimensions=("tenant_id", "env", "day"),
        depends_on_tables=("dws_tenant_daily",), owner="analytics")
    await db_session.commit()
    version = await registry.version(db_session, name="gmv", version=1)
    assert row.current_version == 1
    assert version is not None
    assert version.calc_sql == row.calc_sql


async def test_unknown_table_is_rejected_at_registration(db_session):
    with pytest.raises(repo.MetricDefinitionError, match="unknown"):
        await registry.register(
            db_session, name="bad", display_name="Bad",
            business_definition="bad", calc_sql="SELECT * FROM dws_missing",
            dimensions=("tenant_id",), depends_on_tables=("dws_missing",),
            owner="test")


async def test_semantic_change_requires_approval_and_appends_version(db_session):
    await registry.register(
        db_session, name="gmv", display_name="GMV",
        business_definition="gross merchandise value",
        calc_sql="SELECT SUM(gmv_cents) FROM dws_tenant_daily",
        dimensions=("tenant_id",), depends_on_tables=("dws_tenant_daily",),
        owner="analytics")
    with pytest.raises(repo.MetricApprovalRequired):
        await registry.update(
            db_session, name="gmv",
            calc_sql="SELECT SUM(gmv_cents) + 1 FROM dws_tenant_daily")
    row = await registry.update(
        db_session, name="gmv",
        calc_sql="SELECT SUM(gmv_cents) + 1 FROM dws_tenant_daily",
        approval=repo.MetricApproval("reviewer", "corrected refund policy"))
    assert row.current_version == 2
    old = await registry.version(db_session, name="gmv", version=1)
    new = await registry.version(db_session, name="gmv", version=2)
    assert old.calc_sql != new.calc_sql


async def test_core_seed_is_idempotent_and_covers_required_metrics(db_session):
    first = await registry.seed_core(db_session)
    second = await registry.seed_core(db_session)
    assert len(first) == len(CORE_METRICS)
    assert len(second) == len(CORE_METRICS)
    assert {row.name for row in first} >= {
        "gmv", "gross_margin", "order_count", "refund_rate",
        "inventory_turnover", "agent_hit_rate", "cost",
    }
    assert {row.name for row in await registry.list(db_session)} == {
        metric.name for metric in CORE_METRICS
    }
