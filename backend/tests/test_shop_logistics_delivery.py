"""Launch-gate regression coverage for the real storefront delivery chain.

The tests intentionally cross the ERP fulfillment intent and Order tracking
boundaries without using fake business rows in production.  External carrier
I/O is replaced by a deterministic adapter; all shipment, event and order
state changes still use the real owner-service code and isolated databases.
"""
from contextlib import asynccontextmanager
from datetime import datetime

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor_platform.db_bindings import ORDER
from MAPstore.backend.domain.commerce_order_models import (
    Order, OrderItem, Shipment, TrackingEvent,
)
from MAPstore.backend.domain.erp_models import (
    ErpCarrier, ErpFulfillmentBatch, ErpFulfillmentItem,
)
from MAPstore.backend.platform_services.carriers import (
    RegistrationResult, TrackInfo,
)
from MAPstore.runtime.auth import AuthContext
from MAPstore.services.shop_erp import api as erp_api
from MAPstore.services.shop_erp import fulfillment_saga
from MAPstore.services.shop_erp.carrier_refs import resolve_carrier_code
from MAPstore.services.shop_order import erp_internal_api, tracking_poll


def _auth(tenant_id: str = "seller-a") -> AuthContext:
    return AuthContext(user_id="operator-a", tenant_id=tenant_id, role="owner")


async def test_yunexpress_master_code_resolves_to_order_tracking_adapter_key(
        db_session):
    carrier = ErpCarrier(
        id="carrier-yun-key", tenant_id="seller-a", code="YT-US-01",
        name="YunExpress US", api_type="yuntu", is_active=True)
    db_session.add(carrier)
    await db_session.commit()
    assert await resolve_carrier_code(
        db_session, "seller-a", carrier.id) == "yunexpress"
    assert await resolve_carrier_code(
        db_session, "seller-a", carrier.code) == "yunexpress"


async def test_fulfillment_resolves_carrier_master_to_adapter_key(
        db_session, monkeypatch):
    """A carrier UUID is ERP identity, never a carrier-adapter name."""
    carrier_id = "12345678-1234-1234-1234-123456789012"
    batch = ErpFulfillmentBatch(
        id="batch-carrier", tenant_id="seller-a", carrier=carrier_id,
        status="draft", order_count=1)
    item = ErpFulfillmentItem(
        tenant_id="seller-a", batch_id=batch.id, order_id="order-a",
        order_no="SHOP-A", carrier=carrier_id, status="pending",
        order_item_id="line-a", qty=1)
    db_session.add_all([batch, item, ErpCarrier(
        id=carrier_id, tenant_id="seller-a", code="TRACK17",
        name="17TRACK", api_type="17track", is_active=True)])
    await db_session.commit()

    async def detail(*args, **kwargs):
        return {"id": "order-a", "order_no": "SHOP-A", "items": [{
            "id": "line-a", "product_id": "product-a",
            "variant_id": "variant-a", "qty": 1, "shipped_qty": 0,
            "cancelled_qty": 0}]}

    captured = []

    async def enqueue(*args, **kwargs):
        captured.append(kwargs)
        return object()

    async def no_dispatch(**kwargs):
        return 0

    async def warehouse(*args, **kwargs):
        return "warehouse-a"

    monkeypatch.setattr(erp_api.erp_order_client, "order_detail", detail)
    monkeypatch.setattr(erp_api, "enqueue_fulfillment_saga", enqueue)
    monkeypatch.setattr(erp_api, "dispatch_pending_fulfillment_sagas", no_dispatch)
    monkeypatch.setattr(erp_api, "_default_warehouse", warehouse)
    monkeypatch.setattr(erp_api, "route_fulfillment_package", warehouse)

    result = await erp_api.ship_batch(
        batch.id,
        erp_api.ShipIn(tracking={"order-a": {
            "tracking_no": "YT123456789HK"}}),
        _auth(), db_session)
    assert result["queued"] == 1
    assert captured[0]["carrier"] == "TRACK17"
    assert captured[0]["carrier"] != carrier_id


async def test_fulfillment_rejects_missing_real_tracking_number(
        db_session, monkeypatch):
    """An ERP batch/order id must never be invented as a carrier message."""
    batch = ErpFulfillmentBatch(
        id="batch-no-tracking", tenant_id="seller-a", carrier="17track",
        status="draft", order_count=1)
    db_session.add_all([batch, ErpFulfillmentItem(
        tenant_id="seller-a", batch_id=batch.id, order_id="order-no-track",
        order_no="SHOP-NO-TRACK", carrier="17track", status="pending",
        order_item_id="line-no-track", qty=1)])
    await db_session.commit()

    async def detail(*args, **kwargs):
        return {"id": "order-no-track", "order_no": "SHOP-NO-TRACK",
                "items": [{"id": "line-no-track", "product_id": "p",
                           "variant_id": "v", "qty": 1,
                           "shipped_qty": 0, "cancelled_qty": 0}]}

    async def warehouse(*args, **kwargs):
        return "warehouse-a"

    calls = []

    async def enqueue(*args, **kwargs):
        calls.append(kwargs)

    monkeypatch.setattr(erp_api.erp_order_client, "order_detail", detail)
    monkeypatch.setattr(erp_api, "_default_warehouse", warehouse)
    monkeypatch.setattr(erp_api, "enqueue_fulfillment_saga", enqueue)

    with pytest.raises(HTTPException) as exc:
        await erp_api.ship_batch(
            batch.id, erp_api.ShipIn(), _auth(), db_session)
    assert exc.value.status_code == 422
    assert not calls


async def test_empty_logistics_state_is_successful_and_does_not_call_carrier(
        db_engines, monkeypatch):
    maker = async_sessionmaker(db_engines[ORDER], expire_on_commit=False)

    @asynccontextmanager
    async def owned(_binding):
        async with maker() as db:
            yield db

    calls = []
    monkeypatch.setattr(tracking_poll.db_mod, "session_for", owned)
    monkeypatch.setattr(
        tracking_poll, "get_carrier_adapter",
        lambda carrier: calls.append(carrier))

    assert await tracking_poll.poll_shop_tracking() == 0
    assert calls == []
    async with maker() as db:
        result = await erp_internal_api.list_shipments(
            tenant_id="seller-a", limit=100, db=db)
        assert result["shipments"] == []
        assert result["summary"] == {
            "total": 0, "in_transit": 0, "delivered": 0,
            "exception": 0, "unregistered": 0}


class _Carrier:
    enabled = True
    BATCH_LIMIT = 40

    def __init__(self, info: dict[str, TrackInfo]):
        self.info = info
        self.registered: list[str] = []
        self.batches: list[list[str]] = []

    async def register(self, tracking_no: str) -> RegistrationResult:
        self.registered.append(tracking_no)
        return RegistrationResult(
            registered=True, tracking_number=f"17-{tracking_no}")

    async def get_track_info(self, numbers: list[str]):
        self.batches.append(list(numbers))
        return {number: self.info[number] for number in numbers
                if number in self.info}


@pytest.mark.parametrize("start_status,already_shipped,total_qty", [
    ("paid", 0, 1),
    ("partially_shipped", 1, 2),
])
async def test_durable_saga_creates_real_order_shipment_for_shippable_states(
        db_engines, monkeypatch, start_status, already_shipped, total_qty):
    """ERP checkpointing crosses the real Order shipment owner boundary."""
    from thor_platform.db_bindings import ERP
    from MAPstore.backend.domain.fulfillment_saga_models import ErpFulfillmentSaga
    from MAPstore.backend.domain.commerce_order_models import ShipmentItem

    erp_maker = async_sessionmaker(db_engines[ERP], expire_on_commit=False)
    order_maker = async_sessionmaker(db_engines[ORDER], expire_on_commit=False)
    suffix = start_status
    order_id, line_id = f"order-{suffix}", f"line-{suffix}"
    async with order_maker() as db:
        db.add_all([
            Order(id=order_id, tenant_id="buyer-saga",
                  seller_tenant_id="seller-saga", user_id="buyer-user",
                  order_no=f"SHOP-{suffix}", status=start_status,
                  currency="USD", subtotal_cents=1000, total_cents=1000),
            OrderItem(id=line_id, tenant_id="buyer-saga", order_id=order_id,
                      product_id="product-saga", product_name="Widget",
                      unit_price_cents=1000, qty=total_qty,
                      shipped_qty=already_shipped),
        ])
        await db.commit()
    async with erp_maker() as db:
        batch = ErpFulfillmentBatch(
            id=f"batch-{suffix}", tenant_id="seller-saga",
            carrier="17track", status="processing", order_count=1)
        db.add_all([batch, ErpFulfillmentItem(
            tenant_id="seller-saga", batch_id=batch.id, order_id=order_id,
            order_no=f"SHOP-{suffix}", carrier="17track", status="shipping",
            order_item_id=line_id, qty=1), ErpFulfillmentSaga(
            id=f"saga-{suffix}", tenant_id="seller-saga", batch_id=batch.id,
            order_id=order_id, operation_key=f"fulfillment:{suffix}",
            warehouse_id="warehouse-saga", carrier="17track",
            tracking_no=f"REAL-{suffix}", items=[{
                "order_item_id": line_id, "product_id": "product-saga",
                "variant_id": "", "qty": 1}])])
        await db.commit()

    registered = []

    class RegistrationAdapter:
        enabled = True

        async def register(self, tracking_no):
            registered.append(tracking_no)
            return RegistrationResult(registered=True,
                                      tracking_number=f"17-{tracking_no}")

    class OrderBridge:
        async def create_shipment(self, tenant_id, payload, db=None):
            async with order_maker() as order_db:
                return await erp_internal_api.create_shipment(
                    erp_internal_api.ShipmentCreateIn(**payload),
                    tenant_id=tenant_id, db=order_db)

    async def stock(*args, **kwargs):
        return 0

    monkeypatch.setattr(fulfillment_saga, "atomic_adjust_stock", stock)
    monkeypatch.setattr(fulfillment_saga, "erp_order_client", OrderBridge())
    monkeypatch.setattr(erp_internal_api, "get_carrier_adapter",
                        lambda carrier: RegistrationAdapter())

    async with erp_maker() as db:
        assert await fulfillment_saga.process_fulfillment_saga(
            db, f"saga-{suffix}") is True
        saga = await db.get(ErpFulfillmentSaga, f"saga-{suffix}")
        assert saga.status == "completed"
        assert saga.stock_applied and saga.order_shipment_applied
        assert (await db.get(ErpFulfillmentBatch, f"batch-{suffix}")).status == "shipped"
    async with order_maker() as db:
        order = await db.get(Order, order_id)
        shipment = await db.scalar(select(Shipment).where(
            Shipment.order_id == order_id))
        assert order.status == "shipped"
        assert shipment.tracking_no == f"REAL-{suffix}"
        assert shipment.track17_registered is True
        assert shipment.track17_num == f"17-REAL-{suffix}"
        line = await db.get(OrderItem, line_id)
        assert line.shipped_qty == total_qty
        parcel_line = await db.scalar(select(ShipmentItem).where(
            ShipmentItem.shipment_id == shipment.id))
        assert parcel_line.qty == 1
    assert registered == [f"REAL-{suffix}"]


async def _seed_order(maker, *, order_id: str, buyer: str, seller: str,
                      order_no: str, tracking: list[str],
                      carrier: str = "17track"):
    async with maker() as db:
        order = Order(
            id=order_id, tenant_id=buyer, seller_tenant_id=seller,
            user_id=f"user-{buyer}", order_no=order_no, status="shipped",
            currency="USD", subtotal_cents=1000, total_cents=1000)
        line = OrderItem(
            id=f"line-{order_id}", tenant_id=buyer, order_id=order_id,
            product_id=f"product-{order_id}", product_name="Widget",
            unit_price_cents=1000, qty=len(tracking),
            shipped_qty=len(tracking))
        db.add_all([order, line])
        await db.flush()
        rows = []
        for number in tracking:
            row = Shipment(
                tenant_id=buyer, order_id=order_id, carrier=carrier,
                tracking_no=number, status="shipped")
            db.add(row)
            rows.append(row)
        await db.commit()
        return order.id, [row.id for row in rows]


async def test_yunexpress_poll_persists_events_in_order_owner_database(
        db_engines, monkeypatch):
    """A YunExpress scan is durable Order data, not transient ERP UI data."""
    from thor_platform.config import settings
    from MAPstore.backend.platform_services.yunexpress_client import (
        YunExpressClient,
    )

    monkeypatch.setattr(settings, "YUNEXPRESS_APP_ID", "app-id")
    monkeypatch.setattr(settings, "YUNEXPRESS_APP_SECRET", "app-secret")
    monkeypatch.setattr(settings, "YUNEXPRESS_SOURCE_KEY", "source-key")
    maker = async_sessionmaker(db_engines[ORDER], expire_on_commit=False)
    _, shipment_ids = await _seed_order(
        maker, order_id="order-yun", buyer="buyer-yun", seller="seller-yun",
        order_no="SHOP-YUN", tracking=["YT-REAL-1"],
        carrier="YUNEXPRESS")

    class FakeClient:
        async def track(self, number):
            assert number == "YT-REAL-1"
            return {"events": [{
                "status": "delivered",
                "occurred_at": "2026-09-04T08:00:00Z",
                "location": "Toronto",
                "description": "Delivered to recipient",
            }]}

        async def close(self):
            return None

    monkeypatch.setattr(
        YunExpressClient, "from_settings",
        staticmethod(lambda config: FakeClient()))

    @asynccontextmanager
    async def owned(_binding):
        async with maker() as db:
            yield db

    monkeypatch.setattr(tracking_poll.db_mod, "session_for", owned)
    assert await tracking_poll.poll_shop_tracking() == 1
    async with maker() as db:
        shipment = await db.get(Shipment, shipment_ids[0])
        assert shipment.status == "delivered"
        assert shipment.track17_registered is True
        assert (await db.get(Order, "order-yun")).status == "delivered"
        events = (await db.scalars(select(TrackingEvent).where(
            TrackingEvent.shipment_id == shipment.id))).all()
        assert len(events) == 1
        assert events[0].location == "Toronto"

    # Terminal shipments are not polled again and the event stays deduplicated.
    assert await tracking_poll.poll_shop_tracking() == 0


async def test_tracking_poll_is_idempotent_tenant_scoped_and_exception_safe(
        db_engines, monkeypatch):
    maker = async_sessionmaker(db_engines[ORDER], expire_on_commit=False)
    _, shipment_a = await _seed_order(
        maker, order_id="order-a", buyer="buyer-a", seller="seller-a",
        order_no="SHOP-A", tracking=["A-DELIVERED", "A-EXCEPTION"])
    _, shipment_b = await _seed_order(
        maker, order_id="order-b", buyer="buyer-b", seller="seller-b",
        order_no="SHOP-B", tracking=["B-TRANSIT"])
    event = {"occurred_at": "2026-08-26T01:02:03Z",
             "location": "Hong Kong", "description": "Carrier scan"}
    adapter = _Carrier({
        "17-A-DELIVERED": TrackInfo(status="delivered", events=[event]),
        "17-A-EXCEPTION": TrackInfo(status="exception", events=[event]),
        "17-B-TRANSIT": TrackInfo(status="in_transit", events=[event]),
    })

    @asynccontextmanager
    async def owned(_binding):
        async with maker() as db:
            yield db

    monkeypatch.setattr(tracking_poll.db_mod, "session_for", owned)
    monkeypatch.setattr(tracking_poll, "get_carrier_adapter", lambda _: adapter)

    assert await tracking_poll.poll_shop_tracking() == 3
    assert sorted(adapter.registered) == [
        "A-DELIVERED", "A-EXCEPTION", "B-TRANSIT"]
    async with maker() as db:
        order_a = await db.get(Order, "order-a")
        assert order_a.status == "shipped"  # exception sibling blocks completion
        rows_a = (await db.scalars(select(Shipment).where(
            Shipment.id.in_(shipment_a)))).all()
        assert {row.status for row in rows_a} == {"delivered", "exception"}
        rows_b = (await db.scalars(select(Shipment).where(
            Shipment.id.in_(shipment_b)))).all()
        assert rows_b[0].status == "in_transit"
        events = (await db.scalars(select(TrackingEvent))).all()
        assert len(events) == 3
        assert {row.tenant_id for row in events} == {"buyer-a", "buyer-b"}
        with pytest.raises(HTTPException) as exc:
            await erp_internal_api.shipment_detail(
                shipment_b[0], tenant_id="seller-a", db=db)
        assert exc.value.status_code == 404

    # Only the still-active B shipment is queried again. The same scan is
    # deduplicated and no registration is repeated.
    assert await tracking_poll.poll_shop_tracking() == 1
    assert len(adapter.registered) == 3
    async with maker() as db:
        assert await db.scalar(select(func.count(TrackingEvent.id))) == 3


async def test_all_parcels_must_deliver_before_order_completion(
        db_engines, monkeypatch):
    maker = async_sessionmaker(db_engines[ORDER], expire_on_commit=False)
    _, shipment_ids = await _seed_order(
        maker, order_id="order-multi", buyer="buyer-m", seller="seller-m",
        order_no="SHOP-MULTI", tracking=["M-1", "M-2"])
    adapter = _Carrier({
        "17-M-1": TrackInfo(status="delivered", events=[]),
        "17-M-2": TrackInfo(status="delivered", events=[]),
    })

    @asynccontextmanager
    async def owned(_binding):
        async with maker() as db:
            yield db

    monkeypatch.setattr(tracking_poll.db_mod, "session_for", owned)
    monkeypatch.setattr(tracking_poll, "get_carrier_adapter", lambda _: adapter)
    assert await tracking_poll.poll_shop_tracking() == 2
    async with maker() as db:
        assert (await db.get(Order, "order-multi")).status == "delivered"
        shipments = (await db.scalars(select(Shipment).where(
            Shipment.id.in_(shipment_ids)))).all()
        assert all(row.status == "delivered" for row in shipments)
        assert await db.scalar(select(func.count(TrackingEvent.id))) == 0
