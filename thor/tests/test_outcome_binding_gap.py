"""An unregistered application's signals must not become a terminal memory fact."""

from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest.mark.parametrize("signals, shock_reason", [
    ({"commerce.order.cancel_count": 2}, ""),
    ({}, ""),
    ({"commerce.order.cancel_count": 2}, "provider_outage"),
])
@pytest.mark.asyncio
async def test_missing_outcome_resolver_leaves_decision_unsettled(
        monkeypatch, signals, shock_reason):
    from thor.intelligence.outcome import settler as module

    async def no_shock(*args, **kwargs):
        return shock_reason

    monkeypatch.setattr(module, "_active_shock", no_shock)
    async def no_metric(*args, **kwargs):
        return "", 0

    monkeypatch.setattr(module, "_registry_metric_identity", no_metric)
    decision = SimpleNamespace(
        id="d1", domain="commerce", tenant_id="t1", env="prod",
        expected_signal="commerce.order.cancel_count",
        snapshot_json={"signals": signals},
        acted_at=datetime(2026, 9, 27), activation_lag_sec=0,
        observation_window_sec=0,
    )

    class NoWriteDb:
        def add(self, row):
            raise AssertionError("missing binding wrote an outcome")

    service = module.OutcomeSettler(resolvers={})
    result = await service._settle_one(
        NoWriteDb(), decision, now=datetime(2026, 9, 28))
    assert result is None
    assert service._fail_counts == {}


@pytest.mark.asyncio
async def test_unbound_old_decisions_do_not_starve_later_bound_decisions(monkeypatch):
    from thor.domain.models import AgentDecision, DecisionOutcome
    from thor.intelligence.outcome import settler as module

    monkeypatch.setattr(module, "_CANDIDATE_SCAN_LIMIT", 2)
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        async with engine.begin() as conn:
            await conn.run_sync(AgentDecision.__table__.create)
            await conn.run_sync(DecisionOutcome.__table__.create)
        factory = async_sessionmaker(engine, expire_on_commit=False)
        async with factory() as db:
            for idx, domain in enumerate(("unbound", "unbound", "commerce")):
                db.add(AgentDecision(
                    id=f"d{idx}", tenant_id="t1", env="prod", domain=domain,
                    status="executed", expected_signal="s",
                    acted_at=datetime(2026, 9, 25 + idx),
                    snapshot_json={"signals": {"s": 1}},
                    activation_lag_sec=0, observation_window_sec=0))
            await db.commit()
        service = module.OutcomeSettler(resolvers={
            "unbound": None, "commerce": object()})
        async with factory() as db:
            due = await service._due_candidates(
                db, now=datetime(2026, 9, 28), limit=1)
            assert [row.id for row in due] == ["d2"]
    finally:
        await engine.dispose()
