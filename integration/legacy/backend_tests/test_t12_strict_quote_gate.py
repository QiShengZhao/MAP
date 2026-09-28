"""T12 strict public checkout quote gate and no-side-effect contract."""
import pytest
from sqlalchemy import func, select

from MAPstore.backend.domain.commerce_order_models import Order
from test_shop_tax_api import ADDR_US, _add_rule, _patch_stripe, _setup
from MAPstore.backend.domain.commerce_order_models import TaxRule

pytestmark = pytest.mark.asyncio


async def _quote(client, product, **extra):
    params = {"product_id": product.id, "country": "US", "qty": 1,
              "currency": "USD", **extra}
    return (await client.get("/v1/shop/quote", params=params)).json()


async def _order_payload(product, **extra):
    return {"product_id": product.id, "qty": 1, "currency": "USD",
            "guest_email": "strict-quote@example.com", "address": ADDR_US,
            **extra}


@pytest.mark.parametrize("quote_field", ["missing", "null", "empty"])
async def test_public_order_requires_structured_quote_before_side_effects(
        client, db_session, quote_field):
    _, _, product = await _setup(db_session)
    before_orders = await db_session.scalar(select(func.count(Order.id)))
    payload = await _order_payload(product)
    if quote_field == "null":
        payload["quote_id"] = None
    elif quote_field == "empty":
        payload["quote_id"] = ""
    response = await client.post("/v1/shop/orders", json=payload)
    body = response.json()
    assert response.status_code == 422
    assert body["error"]["code"] == "quote_required"
    assert await db_session.scalar(select(func.count(Order.id))) == before_orders
    assert product.stock == 10


async def test_valid_quote_with_unquoted_fee_fails_closed_before_inventory_or_payment(
        client, db_session):
    _, _, product = await _setup(db_session)
    quote = await _quote(client, product)
    assert quote["quote_id"]
    assert quote["brokerage"]["status"] == "not_quoted"
    response = await client.post(
        "/v1/shop/orders",
        json=await _order_payload(product, quote_id=quote["quote_id"]),
    )
    body = response.json()
    assert response.status_code == 422
    assert body["error"]["code"] == "fee_quote_incomplete"
    assert "brokerage" in body["error"]["details"]["missing"]
    assert product.stock == 10
    assert await db_session.scalar(select(func.count(Order.id))) == 0


async def test_old_quote_returns_structured_409_before_inventory(
        client, db_session):
    _, _, product = await _setup(db_session)
    await _quote(client, product)
    response = await client.post(
        "/v1/shop/orders",
        json=await _order_payload(product, quote_id="0" * 64),
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "quote_stale"
    assert product.stock == 10


async def test_incomplete_fee_retries_are_idempotent_without_checkout_side_effect(
        client, db_session):
    _, _, product = await _setup(db_session)
    quote = await _quote(client, product)
    payload = await _order_payload(
        product, quote_id=quote["quote_id"], quote_snapshot=quote["quote_snapshot"])
    headers = {"Idempotency-Key": "t12-incomplete-fee-retry"}
    first = await client.post("/v1/shop/orders", headers=headers, json=payload)
    second = await client.post("/v1/shop/orders", headers=headers, json=payload)
    assert first.status_code == second.status_code == 422
    assert first.json()["error"]["code"] == second.json()["error"]["code"] == "fee_quote_incomplete"
    assert await db_session.scalar(select(func.count(Order.id))) == 0
    assert product.stock == 10


async def test_public_success_persists_quote_snapshot_and_replays_after_rule_change(
        client, db_session, monkeypatch):
    """A confirmed quote is the money boundary; retries do not re-read TaxRule."""
    pt, zone, product = await _setup(db_session)
    zone.brokerage_fee_cents = 0  # explicit zero is a confirmed fact
    await db_session.commit()
    rule = await _add_rule(db_session, pt.id, country="US", rate_bps=700,
                            incoterm="DDP")
    sink = []
    _patch_stripe(monkeypatch, sink)
    from MAPstore.backend.platform_services import stripe_shop

    async def valid_checkout(*args, **kw):
        sink.append({"items": args[3], "shipping": kw["shipping_fee_cents"],
                     "tax": kw.get("tax_cents", 0)})
        return {"id": "cs_1", "url": "https://checkout.stripe.com/c/pay/cs_1"}

    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", valid_checkout)
    quote = await _quote(client, product)
    assert quote["fee_quote_complete"] is True
    payload = await _order_payload(
        product, quote_id=quote["quote_id"], quote_snapshot=quote["quote_snapshot"])
    headers = {"Idempotency-Key": "t12-quote-snapshot-success"}
    first = await client.post("/v1/shop/orders", headers=headers, json=payload)
    assert first.status_code == 200, first.text
    order = await db_session.get(Order, first.json()["order_id"])
    assert order.quote_id == quote["quote_id"]
    assert order.quote_snapshot["quote_id"] == quote["quote_id"]
    assert order.quote_snapshot["charges"]["brokerage"]["amount_cents"] == 0
    assert order.total_cents == order.quote_snapshot["total_cents"]

    # A later tax-rule edit must not change an exact idempotency replay.
    rule.rate_bps = 2_000
    await db_session.commit()
    second = await client.post("/v1/shop/orders", headers=headers, json=payload)
    assert second.status_code == 200
    assert second.json()["order_id"] == first.json()["order_id"]
    assert sink == [{"items": [{"name": "Widget", "unit_amount": 10_000,
                                  "quantity": 1}],
                     "shipping": 1_000, "tax": 770}]
