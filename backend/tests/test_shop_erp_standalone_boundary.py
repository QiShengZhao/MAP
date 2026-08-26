"""Standalone shop-erp must publish domain events without Agent imports."""

import builtins
from contextlib import asynccontextmanager

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.config import settings
from MAPstore.backend.domain.erp_models import ErpAgentRun, ErpOutboxEvent
from MAPstore.services.shop_erp import events as ev


@pytest.mark.asyncio
async def test_standalone_erp_publishes_inventory_event_without_agent_runtime(
        db_session, monkeypatch):
    event = ErpOutboxEvent(
        tenant_id="standalone-erp",
        event_type="inventory.adjusted",
        idempotency_key="standalone-inventory-adjusted-1",
        payload={"product_id": "p-1", "delta": -1},
    )
    db_session.add(event)
    await db_session.commit()

    @asynccontextmanager
    async def session_for(_db_name):
        yield db_session

    published = []

    async def redis_publish(channel, message):
        published.append((channel, message))

    monkeypatch.setattr(settings, "SERVICE_ROLE", "shop-erp")
    monkeypatch.setattr(ev.db_mod, "session_for", session_for)
    monkeypatch.setattr(ev.redis_client, "publish", redis_publish)

    real_import = builtins.__import__

    def reject_agent_dispatch(name, *args, **kwargs):
        if name == "MAPstore.services.shop_erp.agent_dispatch":
            raise AssertionError("standalone shop-erp imported Agent dispatch")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", reject_agent_dispatch)

    assert await ev.publish_pending_events() == 1
    await db_session.refresh(event)
    assert event.status == "published"
    assert len(published) == 1
    assert published[0][0] == "erp:events:standalone-erp"
    assert "agent_run_id" not in (event.payload or {})
    runs = (await db_session.scalars(select(ErpAgentRun).where(
        ErpAgentRun.tenant_id == "standalone-erp"))).all()
    assert runs == []


def test_default_role_keeps_agent_dispatch_enabled(monkeypatch):
    monkeypatch.setattr(settings, "SERVICE_ROLE", "")
    assert ev._agent_dispatch_enabled() is True
    monkeypatch.setattr(settings, "SERVICE_ROLE", "monolith")
    assert ev._agent_dispatch_enabled() is True


@pytest.mark.asyncio
async def test_agent_rejection_fails_before_erp_write_when_agent_is_excluded(
        monkeypatch):
    from MAPstore.services.shop_erp.api import reject_agent_run

    monkeypatch.setattr(settings, "AGENT_SERVICE_URL", "")
    with pytest.raises(HTTPException) as exc:
        await reject_agent_run("run-not-read", auth=object(), db=object())
    assert exc.value.status_code == 503
    assert "not enabled" in str(exc.value.detail)
