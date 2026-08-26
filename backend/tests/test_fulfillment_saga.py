"""Durable ERP -> Order shipment coordination contracts."""
import asyncio
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from MAPstore.backend.domain.fulfillment_saga_models import ErpFulfillmentSaga
from MAPstore.services.shop_erp import fulfillment_saga

def test_movement_ref_contains_line_and_variant_identity():
    ref = fulfillment_saga.movement_ref(
        order_id="order-1", operation_key="fulfillment:batch:order-1",
        order_item_id="line-2", product_id="product-3", variant_id="variant-4")
    assert "order-1" in ref
    assert "line-2" in ref
    assert "product-3" in ref
    assert "variant-4" in ref


@pytest.mark.asyncio
async def test_order_rpc_retry_does_not_repeat_committed_stock(db_session,
                                                               monkeypatch):
    """A timeout after ERP commit retries only the unfinished remote step."""
    saga = ErpFulfillmentSaga(
        tenant_id="tenant-saga", batch_id="batch-saga", order_id="order-saga",
        operation_key="fulfillment:batch-saga:order-saga",
        warehouse_id="warehouse-saga", carrier="manual", tracking_no="TRK-1",
        items=[{"order_item_id": "line-1", "product_id": "p-1",
                 "variant_id": "v-1", "qty": 1}],
    )
    db_session.add(saga)
    await db_session.commit()

    calls = {"stock": 0, "order": 0}

    async def fake_stock(*args, **kwargs):
        calls["stock"] += 1
        return 0

    class FlakyOrderClient:
        async def create_shipment(self, *args, **kwargs):
            calls["order"] += 1
            if calls["order"] == 1:
                raise OSError("order service timeout")
            return {"ok": True}

    monkeypatch.setattr(fulfillment_saga, "atomic_adjust_stock", fake_stock)
    monkeypatch.setattr(fulfillment_saga, "erp_order_client", FlakyOrderClient())

    assert await fulfillment_saga.dispatch_pending_fulfillment_sagas(db=db_session) == 0
    row = await db_session.scalar(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.id == saga.id))
    assert row.status == "failed"
    assert row.stock_applied is True
    assert row.order_shipment_applied is False
    assert calls == {"stock": 1, "order": 1}

    row.available_at = datetime.utcnow() - timedelta(seconds=1)
    await db_session.commit()
    assert await fulfillment_saga.dispatch_pending_fulfillment_sagas(db=db_session) == 1
    row = await db_session.scalar(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.id == saga.id))
    assert row.status == "completed"
    assert row.stock_applied is True
    assert row.order_shipment_applied is True
    assert calls == {"stock": 1, "order": 2}


@pytest.mark.asyncio
async def test_enqueue_is_idempotent_for_same_operation(db_session):
    kwargs = dict(tenant_id="tenant-idem", batch_id="batch-idem",
                  order_id="order-idem", operation_key="fulfillment:idem",
                  warehouse_id="warehouse", carrier="manual",
                  tracking_no="TRK-IDEM",
                  items=[{"order_item_id": "line", "product_id": "p",
                           "variant_id": "v", "qty": 1}])
    first = await fulfillment_saga.enqueue_fulfillment_saga(db_session, **kwargs)
    await db_session.commit()
    second = await fulfillment_saga.enqueue_fulfillment_saga(db_session, **kwargs)
    assert second.id == first.id
    assert (await db_session.scalars(select(ErpFulfillmentSaga))).all() == [first]


@pytest.mark.asyncio
async def test_two_workers_claim_a_saga_only_once(db_engines):
    """Concurrent polling cannot hand the same intent to two workers."""
    from app.infra.db_bindings import ERP
    maker = async_sessionmaker(db_engines[ERP], expire_on_commit=False)
    async with maker() as writer:
        saga = ErpFulfillmentSaga(
            tenant_id="tenant-claim", batch_id="batch-claim",
            order_id="order-claim", operation_key="fulfillment:claim",
            items=[])
        writer.add(saga)
        await writer.commit()

    async with maker() as first, maker() as second:
        claimed = await asyncio.gather(
            fulfillment_saga._claim(first, limit=1, now=datetime.utcnow()),
            fulfillment_saga._claim(second, limit=1, now=datetime.utcnow()),
        )
    ids = [row.id for rows in claimed for row in rows]
    assert ids.count(saga.id) == 1
