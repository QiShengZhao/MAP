"""ERP -> Catalog stock outbox consumer contract tests."""
from datetime import datetime, timedelta

from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from MAPstore.services.shop_erp.stock_sync import dispatch_pending_stock_sync


class FakeCatalogClient:
    remote = True

    def __init__(self, *, fail=False):
        self.fail = fail
        self.calls = []

    async def adjust_stock_delta(self, **kwargs):
        self.calls.append(kwargs)
        if self.fail:
            raise OSError("catalog unavailable")
        return {"ok": True}


async def _seed_event(db, *, max_attempts=12, fulfill_reserved=False):
    event = ErpOutboxEvent(
        tenant_id="tenant-a",
        event_type="catalog.stock.adjust.requested",
        aggregate_type="stock_movement",
        aggregate_id="movement-1",
        idempotency_key="catalog-stock:movement-1",
        payload={"movement_id": "movement-1", "product_id": "product-1",
                 "variant_id": "", "delta": -2, "reason": "sale",
                 "fulfill_reserved": fulfill_reserved},
        max_attempts=max_attempts,
        available_at=datetime.utcnow(),
    )
    db.add(event)
    await db.commit()
    return event.id


async def test_stock_sync_success_is_idempotent(db_session):
    event_id = await _seed_event(db_session)
    client = FakeCatalogClient()

    assert await dispatch_pending_stock_sync(db=db_session, client=client) == 1
    event = await db_session.get(ErpOutboxEvent, event_id)
    assert event.status == "processed"
    assert event.attempts == 1
    assert event.locked_at is None
    assert client.calls[0]["ref_id"] == "catalog-stock:movement-1"
    assert client.calls[0]["fulfill_reserved"] is False

    # A replay sees the terminal processed state and cannot call Catalog or
    # decrement the same movement twice.
    assert await dispatch_pending_stock_sync(db=db_session, client=client) == 0
    assert len(client.calls) == 1


async def test_stock_sync_preserves_fulfillment_reservation_semantics(db_session):
    await _seed_event(db_session, fulfill_reserved=True)
    client = FakeCatalogClient()

    assert await dispatch_pending_stock_sync(db=db_session, client=client) == 1
    assert client.calls[0]["delta"] == -2
    assert client.calls[0]["fulfill_reserved"] is True


async def test_stock_sync_network_failure_is_persisted_for_retry(db_session):
    event_id = await _seed_event(db_session, max_attempts=3)
    client = FakeCatalogClient(fail=True)

    assert await dispatch_pending_stock_sync(db=db_session, client=client) == 0
    event = await db_session.get(ErpOutboxEvent, event_id)
    assert event.status == "failed"
    assert event.attempts == 1
    assert "catalog unavailable" in event.last_error
    assert event.available_at > datetime.utcnow()

    # Make the retry eligible without sleeping; it gets a fresh attempt and
    # remains retryable until max_attempts is reached.
    event.available_at = datetime.utcnow() - timedelta(seconds=1)
    await db_session.commit()
    assert await dispatch_pending_stock_sync(db=db_session, client=client) == 0
    event = await db_session.get(ErpOutboxEvent, event_id)
    assert event.status == "failed"
    assert event.attempts == 2
    assert len(client.calls) == 2
