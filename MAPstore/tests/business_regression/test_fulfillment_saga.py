"""Durable ERP -> Order shipment coordination contracts."""
import asyncio
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from MAPstore.backend.domain.fulfillment_saga_models import (
    ErpFulfillmentSaga,
    ErpYunExpressBookingReceipt,
)
from MAPstore.backend.domain.catalog_models import Product, ProductVariant
from MAPstore.services.shop_erp import fulfillment_saga


async def _seed_catalog_sku(db_session, tenant_id):
    """Seed owner data consumed through the real Catalog RPC boundary."""
    db_session.add(Product(
        id="p-1", tenant_id=tenant_id, name="Saga Widget",
        price_cents=1000, stock=7, active=True,
    ))
    db_session.add(ProductVariant(
        id="v-1", tenant_id=tenant_id, product_id="p-1",
        sku="SAGA-WIDGET-1", options={"Color": "Black"}, stock=3,
    ))
    await db_session.commit()


def test_movement_ref_contains_line_and_variant_identity():
    ref = fulfillment_saga.movement_ref(
        order_id="order-1", operation_key="fulfillment:batch:order-1",
        order_item_id="line-2", product_id="product-3", variant_id="variant-4")
    assert "order-1" in ref
    assert "line-2" in ref
    assert "product-3" in ref
    assert "variant-4" in ref


@pytest.mark.asyncio
async def test_order_rpc_retry_does_not_repeat_committed_stock(catalog_rpc,
                                                               db_session,
                                                               monkeypatch):
    """A timeout after ERP commit retries only the unfinished remote step."""
    saga = ErpFulfillmentSaga(
        tenant_id="tenant-saga", batch_id="batch-saga", order_id="order-saga",
        operation_key="fulfillment:batch-saga:order-saga",
        warehouse_id="warehouse-saga", carrier="manual", tracking_no="TRK-1",
        items=[{"order_item_id": "line-1", "product_id": "p-1",
                 "variant_id": "v-1", "qty": 1}],
    )
    await _seed_catalog_sku(db_session, saga.tenant_id)
    db_session.add(saga)
    await db_session.commit()

    calls = {"stock": 0, "order": 0}

    async def fake_stock(*args, **kwargs):
        calls["stock"] += 1
        return 0

    class FlakyOrderClient:
        async def order_detail(self, order_id, tenant_id, db=None):
            return {
                "id": order_id,
                "tenant_id": tenant_id,
                "destination_country": "US",
                "items": [{
                    "id": "line-1",
                    "product_id": "p-1",
                    "variant_id": "v-1",
                    "sale_snapshot": {"kind": "physical"},
                }],
            }

        async def create_shipment(self, *args, **kwargs):
            calls["order"] += 1
            if calls["order"] == 1:
                raise OSError("order service timeout")
            return {"id": "shipment-saga-1"}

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
    assert row.order_shipment_id == "shipment-saga-1"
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
async def test_booking_succeeded_intent_waits_for_explicit_handover(db_session):
    """A label booking alone must not move inventory or mark an order shipped."""
    saga = ErpFulfillmentSaga(
        tenant_id="tenant-yun", batch_id="batch-yun", order_id="order-yun",
        operation_key="fulfillment:batch-yun:order-yun",
        warehouse_id="warehouse-yun", carrier="yunexpress",
        tracking_no="YT-REAL-1", items=[], status="booking_succeeded")
    db_session.add(saga)
    await db_session.commit()

    claimed = await fulfillment_saga._claim(
        db_session, limit=10, now=datetime.utcnow())

    assert claimed == []
    await db_session.refresh(saga)
    assert saga.status == "booking_succeeded"


@pytest.mark.asyncio
async def test_yunexpress_saga_uses_immutable_receipt_tracking_for_order_shipment(
        catalog_rpc, db_session, monkeypatch):
    """The Order RPC receives the receipt number, not a mutable UI value."""
    saga = ErpFulfillmentSaga(
        id="saga-receipt-dispatch", tenant_id="tenant-receipt-dispatch",
        batch_id="batch-receipt-dispatch", order_id="order-receipt-dispatch",
        operation_key="fulfillment:receipt-dispatch", warehouse_id="warehouse-1",
        carrier="yunexpress", tracking_no="YT-RECEIPT-DISPATCH",
        items=[{"order_item_id": "line-1", "product_id": "p-1",
                "variant_id": "v-1", "qty": 1}],
    )
    receipt = ErpYunExpressBookingReceipt(
        id="receipt-dispatch", tenant_id=saga.tenant_id, batch_id=saga.batch_id,
        saga_id=saga.id, order_id=saga.order_id, provider="yunexpress",
        service_code="YUN-TEST", customer_order_no="SHOP-DISPATCH",
        destination_country="US", tracking_no=saga.tracking_no,
        payload_sha256="d" * 64, status="accepted")
    await _seed_catalog_sku(db_session, saga.tenant_id)
    db_session.add_all([saga, receipt])
    await db_session.commit()

    stock_calls = []
    shipment_payloads = []

    async def stock(*args, **kwargs):
        stock_calls.append((args, kwargs))
        return 0

    class OrderClient:
        async def order_detail(self, order_id, tenant_id, db=None):
            return {
                "id": order_id,
                "tenant_id": tenant_id,
                "destination_country": "US",
                "items": [{
                    "id": "line-1",
                    "product_id": "p-1",
                    "variant_id": "v-1",
                    "sale_snapshot": {"kind": "physical"},
                }],
            }

        async def create_shipment(self, tenant_id, payload, db=None):
            shipment_payloads.append((tenant_id, payload))
            return {"id": "order-shipment-receipt-1"}

    monkeypatch.setattr(fulfillment_saga, "atomic_adjust_stock", stock)
    monkeypatch.setattr(fulfillment_saga, "erp_order_client", OrderClient())

    assert await fulfillment_saga.process_fulfillment_saga(
        db_session, saga.id) is True
    await db_session.refresh(saga)
    assert saga.order_shipment_applied is True
    assert saga.order_shipment_id == "order-shipment-receipt-1"
    assert shipment_payloads[0][1]["tracking_no"] == "YT-RECEIPT-DISPATCH"
    assert len(stock_calls) == 1


@pytest.mark.asyncio
async def test_yunexpress_saga_refuses_mismatched_receipt_before_stock(
        db_session, monkeypatch):
    saga = ErpFulfillmentSaga(
        id="saga-receipt-conflict", tenant_id="tenant-receipt-conflict",
        batch_id="batch-receipt-conflict", order_id="order-receipt-conflict",
        operation_key="fulfillment:receipt-conflict", warehouse_id="warehouse-1",
        carrier="yunexpress", tracking_no="YT-UI-OVERRIDE",
        items=[{"order_item_id": "line-1", "product_id": "p-1",
                "variant_id": "v-1", "qty": 1}],
    )
    receipt = ErpYunExpressBookingReceipt(
        id="receipt-conflict", tenant_id=saga.tenant_id, batch_id=saga.batch_id,
        saga_id=saga.id, order_id=saga.order_id, provider="yunexpress",
        service_code="YUN-TEST", customer_order_no="SHOP-CONFLICT",
        destination_country="US", tracking_no="YT-PROVIDER-1",
        payload_sha256="e" * 64, status="accepted")
    db_session.add_all([saga, receipt])
    await db_session.commit()

    async def must_not_move_stock(*args, **kwargs):
        raise AssertionError("receipt mismatch must stop before stock movement")

    monkeypatch.setattr(fulfillment_saga, "atomic_adjust_stock", must_not_move_stock)
    with pytest.raises(RuntimeError, match="booking receipt conflicts"):
        await fulfillment_saga.process_fulfillment_saga(db_session, saga.id)


@pytest.mark.asyncio
async def test_two_workers_claim_a_saga_only_once(db_engines):
    """Concurrent polling cannot hand the same intent to two workers."""
    from MAPstore.core.db_bindings import ERP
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
