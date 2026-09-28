"""API contracts for the buyer-owned transaction status projection.

The fixtures persist Order-owned facts directly.  They do not call a payment
provider, synthesize a webhook, or claim that a sandbox charge succeeded.
"""

from datetime import datetime

import pytest
from sqlalchemy import select

from thor.domain.models import TenantMember, User
from MAPstore.backend.domain.commerce_order_models import (
    Order,
    OrderItem,
    PaymentRefundReceipt,
    RefundRequest,
    Shipment,
    ShipmentItem,
)
from test_shop_round6 import _register


pytestmark = pytest.mark.asyncio


async def _buyer(client, db_session, email: str, tenant_name: str):
    _, headers = await _register(client, email, tenant_name)
    user = await db_session.scalar(select(User).where(User.email == email))
    assert user is not None
    membership = await db_session.scalar(select(TenantMember).where(
        TenantMember.user_id == user.id))
    assert membership is not None
    return user, membership.tenant_id, headers


async def _transaction_order(db_session, buyer: User, tenant_id: str) -> Order:
    order = Order(
        tenant_id=tenant_id,
        seller_tenant_id="seller-transaction-status",
        user_id=buyer.id,
        order_no="SHOP-TRANSACTION-STATUS",
        status="partially_shipped",
        currency="USD",
        subtotal_cents=1000,
        total_cents=1000,
        payment_provider="stripe",
        payment_ref="pi_local_authoritative_fact",
        refunded_cents=250,
    )
    db_session.add(order)
    await db_session.flush()

    item = OrderItem(
        tenant_id=tenant_id,
        order_id=order.id,
        product_id="product-transaction-status",
        product_name="Transaction fixture item",
        unit_price_cents=500,
        qty=2,
    )
    db_session.add(item)
    await db_session.flush()

    delivered = Shipment(
        tenant_id=tenant_id,
        order_id=order.id,
        carrier="Carrier A",
        tracking_no="DELIVERED-1",
        status="delivered",
        delivered_at=datetime.utcnow(),
    )
    in_transit = Shipment(
        tenant_id=tenant_id,
        order_id=order.id,
        carrier="Carrier B",
        tracking_no="IN-TRANSIT-1",
        status="in_transit",
    )
    db_session.add_all([delivered, in_transit])
    await db_session.flush()
    db_session.add_all([
        ShipmentItem(tenant_id=tenant_id, shipment_id=delivered.id,
                     order_item_id=item.id, qty=1),
        ShipmentItem(tenant_id=tenant_id, shipment_id=in_transit.id,
                     order_item_id=item.id, qty=1),
        PaymentRefundReceipt(
            tenant_id=tenant_id,
            provider="stripe",
            provider_refund_id="re_local_authoritative_fact",
            order_id=order.id,
            order_no=order.order_no,
            payment_ref=order.payment_ref,
            amount_cents=250,
            cumulative_refunded_cents=250,
            currency="USD",
            idempotency_key="refund-local-authoritative-fact",
            source="order_execution",
        ),
        RefundRequest(
            tenant_id=tenant_id,
            user_id=buyer.id,
            order_id=order.id,
            reason="Pending buyer request",
            amount_cents=400,
            status="pending",
        ),
    ])
    await db_session.commit()
    return order


async def test_buyer_order_list_and_detail_project_transaction_facts(
        client, db_session):
    buyer, tenant_id, headers = await _buyer(
        client, db_session, "transaction-buyer@example.com", "transaction-buyer")
    order = await _transaction_order(db_session, buyer, tenant_id)
    # The pending RefundRequest created with the order is the unconfirmed
    # buyer fact. This successful EUR receipt must not mix with a USD order.
    db_session.add(
        PaymentRefundReceipt(
            tenant_id=tenant_id,
            provider="stripe",
            provider_refund_id="re_eur_local_fact",
            order_id=order.id,
            order_no=order.order_no,
            payment_ref=order.payment_ref,
            amount_cents=999,
            cumulative_refunded_cents=999,
            currency="EUR",
            idempotency_key="refund-eur-local-fact",
        ))
    await db_session.commit()

    listed = await client.get("/v1/shop/orders", headers=headers)
    assert listed.status_code == 200, listed.text
    list_order = next(row for row in listed.json()["orders"]
                      if row["id"] == order.id)

    detail = await client.get(f"/v1/shop/orders/{order.id}", headers=headers)
    assert detail.status_code == 200, detail.text

    expected_fulfillment = {
        "status": "partially_delivered",
        "shipment_count": 2,
        "delivered_shipment_count": 1,
        "active_shipment_count": 1,
    }
    assert list_order["fulfillment_summary"] == expected_fulfillment
    assert detail.json()["fulfillment_summary"] == expected_fulfillment
    # The public API exposes the Order's local refund tally. It intentionally
    # does not expose or recreate provider refund evidence here.
    assert list_order["refunded_cents"] == 250
    assert detail.json()["refunded_cents"] == 250
    expected_refunds = {
        "currency": "USD",
        "request": {
            "status": "pending",
            "requested_cents": 400,
            "full_order_request": False,
        },
        "provider_verified": {
            "receipt_count": 1,
            "cumulative_refunded_cents": 250,
        },
    }
    assert list_order["refund_summary"] == expected_refunds
    assert detail.json()["refund_summary"] == expected_refunds
    for summary in (list_order["refund_summary"], detail.json()["refund_summary"]):
        assert "payment_ref" not in summary
        assert "provider_refund_id" not in summary
        assert "idempotency_key" not in summary


async def test_transaction_status_becomes_delivered_only_after_all_packages(
        client, db_session):
    buyer, tenant_id, headers = await _buyer(
        client, db_session, "delivery-buyer@example.com", "delivery-buyer")
    order = await _transaction_order(db_session, buyer, tenant_id)
    shipments = (await db_session.scalars(
        select(Shipment).where(Shipment.order_id == order.id))).all()
    for shipment in shipments:
        shipment.status = "delivered"
        shipment.delivered_at = datetime.utcnow()
    await db_session.commit()

    detail = await client.get(f"/v1/shop/orders/{order.id}", headers=headers)
    assert detail.status_code == 200, detail.text
    assert detail.json()["fulfillment_summary"] == {
        "status": "delivered",
        "shipment_count": 2,
        "delivered_shipment_count": 2,
        "active_shipment_count": 0,
    }


async def test_other_buyer_cannot_read_transaction_status(
        client, db_session):
    buyer, tenant_id, _ = await _buyer(
        client, db_session, "owner-buyer@example.com", "owner-buyer")
    order = await _transaction_order(db_session, buyer, tenant_id)
    _, _, other_headers = await _buyer(
        client, db_session, "other-buyer@example.com", "other-buyer")

    response = await client.get(f"/v1/shop/orders/{order.id}", headers=other_headers)
    assert response.status_code == 404
