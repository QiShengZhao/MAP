from datetime import datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from MAPstore.services.shop_catalog.internal_api import router, verify_internal
from MAPstore.services.shop_erp.connector_api import published_event_batch


@pytest.mark.asyncio
async def test_published_event_batch_is_ordered_cursor_paged_and_excludes_unpublished():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(ErpOutboxEvent.__table__.create)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    base = datetime(2026, 9, 1)
    async with factory() as db:
        db.add_all([
            ErpOutboxEvent(id="e-b", tenant_id="tenant-1",
                event_type="order.refunded", payload={"order_id": "o1"},
                idempotency_key="b", status="published",
                created_at=base, published_at=base),
            ErpOutboxEvent(id="e-a", tenant_id="tenant-1",
                event_type="order.cancelled", payload={},
                idempotency_key="a", status="published",
                created_at=base, published_at=base),
            ErpOutboxEvent(id="e-c", tenant_id="tenant-1",
                event_type="price.changed", payload={},
                idempotency_key="c", status="pending",
                created_at=base + timedelta(seconds=1), published_at=None),
        ])
        await db.commit()

        first = await published_event_batch(db, limit=1)
        second = await published_event_batch(
            db, limit=1, after_published_at=datetime.fromisoformat(
                first["next_published_at"]),
            after_id=first["next_id"])
        exhausted = await published_event_batch(
            db, limit=1, after_published_at=datetime.fromisoformat(
                second["next_published_at"]),
            after_id=second["next_id"])

    await engine.dispose()
    assert [row["id"] for row in first["events"]] == ["e-a"]
    assert [row["id"] for row in second["events"]] == ["e-b"]
    assert first["has_more"] is True
    assert second["has_more"] is False
    assert exhausted["events"] == []
    assert set(first["events"][0]) == {
        "id", "tenant_id", "event_type", "payload", "created_at",
        "published_at",
    }


def test_published_signal_route_requires_internal_service_authentication():
    route = next(route for route in router.routes
                 if route.path.endswith("/signals/published-events"))
    assert any(dependency.call is verify_internal
               for dependency in route.dependant.dependencies)
