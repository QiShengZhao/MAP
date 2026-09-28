"""Cart checkout round-trips the server quote without bypassing money gates."""
import pytest
from sqlalchemy import func, select

from MAPstore.backend.domain.commerce_order_models import Order
from test_shop_tax_api import ADDR_US, _add_rule, _setup


@pytest.mark.asyncio
async def test_cart_snapshot_missing_tampered_and_success(client, db_session, monkeypatch):
    tenant, zone, product = await _setup(db_session)
    zone.brokerage_fee_cents = 37
    await db_session.commit()
    await _add_rule(db_session, tenant.id, country="US", rate_bps=700, incoterm="DDP")
    response = await client.get("/v1/shop/quote", params={
        "items": f"{product.id}:1", "country": "US", "currency": "USD",
    })
    assert response.status_code == 200, response.text
    quote = response.json()
    assert quote["fee_quote_complete"] is True

    from MAPstore.backend.platform_services import stripe_shop
    calls = []

    async def checkout(self, order_no, currency, items, **kwargs):
        calls.append({"currency": currency, "items": items, **kwargs})
        return {"id": "cs_snapshot_contract", "url": "https://checkout.stripe.com/c/pay/cs_snapshot_contract"}

    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_checkout_session", checkout)
    payload = {
        "guest_email": "snapshot-contract@example.test", "session_id": "",
        "address": ADDR_US,
        "items": [{"product_id": product.id, "qty": 1, "customization": {}}],
        "currency": "USD", "quote_id": quote["quote_id"],
    }
    missing = await client.post("/v1/shop/orders", json=payload,
                                headers={"Idempotency-Key": "snapshot-missing"})
    assert missing.status_code == 422, missing.text
    assert missing.json()["error"]["code"] == "quote_snapshot_required"

    payload["quote_snapshot"] = {**quote["quote_snapshot"], "total_cents": 1}
    tampered = await client.post("/v1/shop/orders", json=payload,
                                 headers={"Idempotency-Key": "snapshot-tampered"})
    assert tampered.status_code == 409, tampered.text
    assert calls == []
    assert await db_session.scalar(select(func.count(Order.id))) == 0
    await db_session.refresh(product)
    assert product.stock == 10

    payload["quote_snapshot"] = quote["quote_snapshot"]
    headers = {"Idempotency-Key": "snapshot-complete"}
    created = await client.post("/v1/shop/orders", json=payload, headers=headers)
    assert created.status_code == 200, created.text
    order = await db_session.get(Order, created.json()["order_id"])
    assert order.quote_snapshot == quote["quote_snapshot"]
    assert order.total_cents == quote["total_cents"]
    assert order.brokerage_fee_cents == 37
    replay = await client.post("/v1/shop/orders", json=payload, headers=headers)
    assert replay.status_code == 200, replay.text
    assert replay.json()["order_id"] == order.id
    assert len(calls) == 1
    provider = calls[0]
    assert provider["currency"] == quote["currency"]
    assert (sum(item["unit_amount"] * item["quantity"] for item in provider["items"])
            + provider["shipping_fee_cents"] + provider["tax_cents"]) == order.total_cents
    assert provider["metadata"]["quote_id"] == quote["quote_id"]
