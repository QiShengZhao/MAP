"""ORDER-owned domain outbox durability and delivery contract."""
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from MAPstore.backend.domain.order_event_models import OrderDomainEvent
from MAPstore.services.shop_order import domain_event_outbox as outbox
from MAPstore.services.shop_order import order_statemachine as osm

pytestmark = pytest.mark.asyncio


class FakeOrder:
    id = "order-outbox-1"
    order_no = "SHOP-OUTBOX-1"
    status = osm.PAID
    tenant_id = seller_tenant_id = "tenant-outbox"
    total_cents = 1000
    refunded_cents = 0
    currency = "USD"


async def test_event_is_in_same_transaction_and_rollback_removes_it(db_session):
    osm._record_domain_event(db_session, FakeOrder(), osm.PAID, osm.SHIPPED,
                             "test")
    await db_session.flush()
    row = await db_session.scalar(select(OrderDomainEvent).where(
        OrderDomainEvent.idempotency_key == "order-status:order-outbox-1:shipped:0"))
    assert row is not None
    row_id = row.id
    await db_session.rollback()
    assert await db_session.scalar(select(OrderDomainEvent).where(
        OrderDomainEvent.id == row_id)) is None


async def test_worker_publishes_idempotently_and_marks_failure_dead(
        db_session, monkeypatch):
    event = OrderDomainEvent(
        tenant_id="tenant-outbox", event_type="order.shipped",
        aggregate_type="order", aggregate_id="order-outbox-1",
        idempotency_key="worker-once", payload={"order_id": "order-outbox-1"},
        available_at=datetime.utcnow(), max_attempts=3)
    db_session.add(event)
    await db_session.commit()

    calls = []
    async def publish(row):
        calls.append(row.id)
    monkeypatch.setattr(outbox, "_publish_redis", publish)

    @asynccontextmanager
    async def session_for(_db):
        yield db_session
    monkeypatch.setattr(outbox.db_mod, "session_for", session_for)

    assert await outbox.publish_pending_events() == 1
    await db_session.refresh(event)
    assert event.status == "published" and calls == [event.id]
    assert await outbox.publish_pending_events() == 0

    failed = OrderDomainEvent(
        tenant_id="tenant-outbox", event_type="order.failed",
        aggregate_type="order", aggregate_id="order-outbox-1",
        idempotency_key="worker-dead", payload={},
        available_at=datetime.utcnow() - timedelta(seconds=1), max_attempts=1)
    db_session.add(failed)
    await db_session.commit()
    async def fail(_row):
        raise RuntimeError("bus down")
    monkeypatch.setattr(outbox, "_publish_redis", fail)
    assert await outbox.publish_pending_events() == 0
    await db_session.refresh(failed)
    assert failed.status == outbox.DEAD and failed.attempts == 1
