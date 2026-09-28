"""Commerce maintenance runs at its owner, once per cooldown across replicas."""

import asyncio
from types import SimpleNamespace

import pytest


class FakeRedis:
    def __init__(self):
        self.values = {}
        self.down = False

    async def set(self, key, value, *, nx=False, ex=None):
        if self.down:
            raise ConnectionError("redis down")
        if nx and key in self.values:
            return False
        self.values[key] = value
        return True

    async def exists(self, key):
        if self.down:
            raise ConnectionError("redis down")
        return key in self.values

    async def eval(self, script, count, key, token):
        assert count == 1
        if self.values.get(key) == token:
            del self.values[key]
            return 1
        return 0


@pytest.mark.asyncio
async def test_maintenance_serializes_and_throttles_replicas():
    from MAPstore.core.maintenance import run_owned_maintenance

    redis = FakeRedis()
    started = asyncio.Event()
    finish = asyncio.Event()
    calls = []

    async def work():
        calls.append(1)
        started.set()
        await finish.wait()
        return {"cancelled": 1}

    first = asyncio.create_task(run_owned_maintenance(
        "order.cancel_unpaid", work, interval_seconds=60,
        lease_seconds=300, redis=redis))
    await started.wait()
    assert await run_owned_maintenance(
        "order.cancel_unpaid", work, interval_seconds=60,
        lease_seconds=300, redis=redis) is None
    finish.set()
    assert await first == {"cancelled": 1}
    assert await run_owned_maintenance(
        "order.cancel_unpaid", work, interval_seconds=60,
        lease_seconds=300, redis=redis) is None
    assert calls == [1]


@pytest.mark.asyncio
async def test_maintenance_failure_releases_lock_without_cooldown():
    from MAPstore.core.maintenance import run_owned_maintenance

    redis = FakeRedis()

    async def broken():
        raise RuntimeError("owner DB down")

    with pytest.raises(RuntimeError, match="owner DB down"):
        await run_owned_maintenance(
            "support.sla", broken, interval_seconds=60,
            lease_seconds=300, redis=redis)
    assert redis.values == {}
    redis.down = True
    with pytest.raises(ConnectionError, match="redis down"):
        await run_owned_maintenance(
            "support.sla", broken, interval_seconds=60,
            lease_seconds=300, redis=redis)


@pytest.mark.asyncio
async def test_order_and_support_ticks_call_only_their_owner_sessions(monkeypatch):
    from MAPstore.services.shop_order import maintenance as order_maintenance
    from MAPstore.services.shop_support import maintenance as support_maintenance

    seen = []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    def session_for(owner):
        seen.append(("session", owner))
        return Session()

    async def run_once(name, work, **kwargs):
        seen.append(("job", name))
        return await work()

    async def cancel(db, cutoff):
        seen.append(("cancel", cutoff))
        return {"cancelled": 2, "confirmed": 0}

    async def scan(db, *, now, tenant_id):
        seen.append(("scan", tenant_id))
        return 3

    monkeypatch.setattr(order_maintenance, "session_for", session_for)
    monkeypatch.setattr(order_maintenance, "run_owned_maintenance", run_once,
                        raising=False)
    monkeypatch.setattr(order_maintenance, "cancel_unpaid", cancel)
    monkeypatch.setattr(support_maintenance, "session_for", session_for,
                        raising=False)
    monkeypatch.setattr(support_maintenance, "run_owned_maintenance", run_once,
                        raising=False)
    monkeypatch.setattr(support_maintenance, "scan_sla_breaches", scan)
    assert await order_maintenance.cancel_unpaid_tick() == {
        "cancelled": 2, "confirmed": 0}
    assert await support_maintenance.sla_breach_tick() == 3
    assert ("session", "order") in seen
    assert ("session", "support") in seen
    assert ("job", "order.cancel_unpaid") in seen
    assert ("job", "support.sla_breaches") in seen
    assert ("scan", "") in seen


@pytest.mark.asyncio
async def test_catalog_low_stock_tick_requires_explicit_platform_tenant(monkeypatch):
    from MAPstore.core.config import settings
    from MAPstore.services.shop_catalog import maintenance

    monkeypatch.setattr(settings, "COMMERCE_PLATFORM_TENANT_ID", "")
    with pytest.raises(RuntimeError, match="platform tenant"):
        await maintenance.low_stock_tick()


@pytest.mark.asyncio
async def test_catalog_low_stock_tick_uses_only_catalog_session(monkeypatch):
    from MAPstore.core.config import settings
    from MAPstore.services.shop_catalog import maintenance

    monkeypatch.setattr(settings, "COMMERCE_PLATFORM_TENANT_ID", "platform-t1")
    seen = []

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    def session_for(owner):
        seen.append(("session", owner))
        return Session()

    async def run_once(name, work, **kwargs):
        seen.append(("job", name))
        return await work()

    async def run_kinds(db, tenant_id, kinds):
        seen.append(("run", tenant_id, tuple(kinds)))
        return [SimpleNamespace(status="completed")]

    monkeypatch.setattr(maintenance, "session_for", session_for)
    monkeypatch.setattr(maintenance, "run_owned_maintenance", run_once)
    monkeypatch.setattr(maintenance, "run_kinds", run_kinds)
    await maintenance.low_stock_tick()
    assert seen == [
        ("job", "catalog.low_stock"), ("session", "catalog"),
        ("run", "platform-t1", ("low_stock_patrol",)),
    ]


@pytest.mark.asyncio
async def test_catalog_failed_automation_does_not_consume_cooldown(monkeypatch):
    from MAPstore.core.config import settings
    from MAPstore.services.shop_catalog import maintenance

    monkeypatch.setattr(settings, "COMMERCE_PLATFORM_TENANT_ID", "platform-t1")
    redis = FakeRedis()

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

    async def failed(db, tenant_id, kinds):
        return [SimpleNamespace(status="failed")]

    async def run_real(name, work, **kwargs):
        from MAPstore.core.maintenance import run_owned_maintenance
        return await run_owned_maintenance(name, work, redis=redis, **kwargs)

    monkeypatch.setattr(maintenance, "session_for", lambda owner: Session())
    monkeypatch.setattr(maintenance, "run_kinds", failed)
    monkeypatch.setattr(maintenance, "run_owned_maintenance", run_real)
    with pytest.raises(RuntimeError, match="low-stock"):
        await maintenance.low_stock_tick()
    assert "commerce:maintenance:cooldown:catalog.low_stock" not in redis.values
