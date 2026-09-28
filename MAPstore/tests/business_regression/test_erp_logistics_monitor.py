"""ERP carrier references and Order-owned logistics monitor regressions."""
from datetime import datetime, timedelta

import pytest

from MAPstore.backend.domain.commerce_order_models import (
    Order, Shipment, TrackingEvent, tracking_event_fingerprint,
)
from MAPstore.backend.domain.erp_models import ErpCarrier
from MAPstore.runtime.auth import AuthContext

pytestmark = pytest.mark.asyncio


async def test_carrier_id_resolves_to_stable_code_and_manual_refs_survive(
        db_session):
    from MAPstore.services.shop_erp.carrier_refs import resolve_carrier_code

    track17 = ErpCarrier(tenant_id="seller-a", code="17track",
                         name="17TRACK", api_type="17track")
    china_post = ErpCarrier(tenant_id="seller-a", code="17track:3011",
                            name="中国邮政", api_type="17track")
    foreign = ErpCarrier(tenant_id="seller-b", code="track17",
                         name="Foreign 17TRACK", api_type="17track")
    db_session.add_all([track17, china_post, foreign])
    await db_session.commit()

    assert await resolve_carrier_code(
        db_session, "seller-a", track17.id) == "17track"
    assert await resolve_carrier_code(
        db_session, "seller-a", "17track") == "17track"
    assert await resolve_carrier_code(
        db_session, "seller-a", china_post.id) == "17track:3011"
    assert await resolve_carrier_code(
        db_session, "seller-a", "manual-dhl") == "manual-dhl"
    # Never resolve another tenant's UUID; preserving it is the safe historical
    # manual-carrier fallback and prevents a cross-tenant metadata leak.
    assert await resolve_carrier_code(
        db_session, "seller-a", foreign.id) == foreign.id


async def test_order_owner_logistics_monitor_is_tenant_scoped_and_aggregated(
        db_session):
    from MAPstore.services.shop_order.erp_internal_api import list_shipments

    now = datetime.utcnow()
    own_orders = [
        Order(tenant_id="buyer-1", seller_tenant_id="seller-a", user_id="",
              order_no="SHOP-LOG-TRANSIT", status="shipped", total_cents=100),
        Order(tenant_id="buyer-2", seller_tenant_id="seller-a", user_id="",
              order_no="SHOP-LOG-DONE", status="delivered", total_cents=200),
        Order(tenant_id="buyer-3", seller_tenant_id="seller-a", user_id="",
              order_no="SHOP-LOG-ERROR", status="shipped", total_cents=300),
    ]
    foreign_order = Order(
        tenant_id="buyer-x", seller_tenant_id="seller-b", user_id="",
        order_no="SHOP-FOREIGN", status="shipped", total_cents=999)
    db_session.add_all([*own_orders, foreign_order])
    await db_session.flush()
    shipments = [
        Shipment(tenant_id="buyer-1", order_id=own_orders[0].id,
                 carrier="17track:3011", tracking_no="TRACK-A", status="in_transit",
                 shipped_at=now - timedelta(days=2), track17_registered=False),
        Shipment(tenant_id="buyer-2", order_id=own_orders[1].id,
                 carrier="17track", tracking_no="TRACK-B", status="delivered",
                 shipped_at=now - timedelta(days=3), delivered_at=now,
                 track17_registered=True),
        Shipment(tenant_id="buyer-3", order_id=own_orders[2].id,
                 carrier="manual-dhl", tracking_no="TRACK-C", status="exception",
                 shipped_at=now - timedelta(days=1), track17_registered=False),
        Shipment(tenant_id="buyer-x", order_id=foreign_order.id,
                 carrier="17track", tracking_no="TRACK-FOREIGN",
                 status="in_transit", shipped_at=now,
                 track17_registered=True),
    ]
    db_session.add_all(shipments)
    await db_session.flush()
    event_time = now - timedelta(hours=1)
    db_session.add(TrackingEvent(
        tenant_id="buyer-1", shipment_id=shipments[0].id,
        occurred_at=event_time, location="Hong Kong",
        description="Departed facility",
        event_fingerprint=tracking_event_fingerprint(
            event_time, "Hong Kong", "Departed facility")))
    await db_session.commit()

    result = await list_shipments(
        tenant_id="seller-a", limit=100, db=db_session)
    assert {row["order_no"] for row in result["shipments"]} == {
        "SHOP-LOG-TRANSIT", "SHOP-LOG-DONE", "SHOP-LOG-ERROR"}
    assert result["summary"] == {
        "total": 3, "in_transit": 1, "delivered": 1,
        "exception": 1, "unregistered": 1,
    }
    transit = next(row for row in result["shipments"]
                   if row["tracking_no"] == "TRACK-A")
    assert transit["event_count"] == 1
    assert transit["tracking_supported"] is True
    assert transit["latest_event"]["description"] == "Departed facility"
    assert transit["shipped_at"] and transit["delivered_at"] is None

    filtered = await list_shipments(
        tenant_id="seller-a", status="delivered", q="SHOP-LOG",
        limit=100, db=db_session)
    assert [row["tracking_no"] for row in filtered["shipments"]] == ["TRACK-B"]
    # Overview cards stay tenant-wide while status/q filter the table rows.
    assert filtered["summary"]["total"] == 3
    assert filtered["summary"]["delivered"] == 1
    unregistered = await list_shipments(
        tenant_id="seller-a", status="unregistered", limit=100,
        db=db_session)
    assert {row["tracking_no"] for row in unregistered["shipments"]} == {
        "TRACK-A"}
    assert unregistered["summary"]["unregistered"] == 1
    manual = next(row for row in result["shipments"]
                  if row["tracking_no"] == "TRACK-C")
    assert manual["tracking_supported"] is False


async def test_erp_logistics_route_forwards_authenticated_tenant(monkeypatch):
    from MAPstore.services.shop_erp import api

    captured = {}

    async def fake_list(tenant_id, **kwargs):
        captured.update(tenant_id=tenant_id, **kwargs)
        return {"shipments": [], "summary": {"total": 0}}

    monkeypatch.setattr(api.erp_order_client, "list_shipments", fake_list)
    auth = AuthContext(user_id="operator", tenant_id="seller-a", role="operator")
    result = await api.logistics_shipments(
        status="in_transit", q="TRACK", limit=50, auth=auth)
    assert result["shipments"] == []
    assert captured == {
        "tenant_id": "seller-a", "status": "in_transit",
        "q": "TRACK", "limit": 50,
    }
