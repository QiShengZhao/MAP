"""商城第六轮：计重运费、商品详情、发货后售后、部分退款、webhook 幂等。"""
import pytest
from sqlalchemy import select

from thor.domain.models import Tenant, User, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order, RefundRequest, ShippingZone

pytestmark = pytest.mark.asyncio

ADDR = {"name": "John", "phone": "123", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}


# ---------- 计重运费（纯函数，不依赖数据库） ----------
def test_quote_fee_weight_tiers():
    from MAPstore.services.shop_order.api import _quote_fee

    class Z:
        base_fee_cents = 500
        addl_item_fee_cents = 100
        per_kg_fee_cents = 400
        free_weight_g = 500

    z = Z()
    # 未超免重：仍是件数计费
    assert _quote_fee(z, 1, 300) == 500
    assert _quote_fee(z, 2, 500) == 600
    # 超出 500g 的部分按 4.00/kg 计：1500g → 计费 1000g → +400
    assert _quote_fee(z, 1, 1500) == 900
    # 不足 1kg 向上取整到分：超 250g → 400*250/1000 = 100
    assert _quote_fee(z, 1, 750) == 600
    # 除不尽时进位，不产生少收
    assert _quote_fee(z, 1, 501) == 501


def test_quote_fee_without_weight_rate_is_unchanged():
    """未配置计重费率的分区必须与老公式逐分一致（存量分区不涨价）。"""
    from MAPstore.services.shop_order.api import _quote_fee

    class Z:
        base_fee_cents = 500
        addl_item_fee_cents = 100
        per_kg_fee_cents = 0
        free_weight_g = 0

    z = Z()
    for qty in (1, 2, 5):
        for weight in (0, 100, 9999):
            assert _quote_fee(z, qty, weight) == 500 + (qty - 1) * 100


def test_total_weight_sums_lines():
    from MAPstore.services.shop_order.api import _total_weight

    class P:
        def __init__(self, w):
            self.weight_g = w

    assert _total_weight([(P(120), 2), (P(300), 1)]) == 540
    assert _total_weight([(P(None), 3)]) == 0
    assert _total_weight([]) == 0


# ---------- 用例装配 ----------
async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant_name})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session):
    cred, _ = await _register(client, "r6boss@x.com", "r6-boss")
    user = await db_session.scalar(select(User).where(
        User.email == cred["email"]))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _setup_shop(db_session, per_kg=0, free_g=0, weight_g=0):
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
    zone = ShippingZone(tenant_id=pt.id, name="北美", countries=["US", "CA"],
                        base_fee_cents=500, addl_item_fee_cents=100,
                        per_kg_fee_cents=per_kg, free_weight_g=free_g)
    db_session.add(zone)
    await db_session.flush()
    product = Product(tenant_id=pt.id, name="测试杯子", price_cents=1999,
                      stock=5, zone_id=zone.id, weight_g=weight_g,
                      payment_provider="stripe")
    db_session.add(product)
    await db_session.commit()
    return zone, product


def _patch_stripe(monkeypatch):
    from MAPstore.backend.platform_services import stripe_shop

    def fake_init(self, api_key="", base_url="", timeout=20.0):
        self.api_key = api_key or "sk_test_x"
        self.base_url = base_url or "https://api.stripe.com"
        self.timeout = timeout

    async def fake(self, order_no, currency, items, shipping_fee_cents, **kw):
        # T04 的 Stripe adapter treats the raw ``id`` as provider_ref and
        # requires the real hosted Checkout URL shape.  Keep this fixture a
        # provider-shaped Checkout Session rather than bypassing validation.
        return {
            "id": "cs_test_shop_round6",
            "url": "https://checkout.stripe.com/c/pay/cs_test_shop_round6",
            "status": "open",
            "payment_status": "unpaid",
            "mode": "payment",
        }
    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__", fake_init)
    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", fake)


async def _paid_order(client, db_session, monkeypatch, headers, product,
                      qty=1, status="paid"):
    _patch_stripe(monkeypatch)
    r = await client.post("/v1/shop/orders", headers=headers,
                          json={"product_id": product.id, "qty": qty,
                                "address": ADDR})
    assert r.status_code == 200, r.text
    order = await db_session.get(Order, r.json()["order_id"])
    order.status = status
    order.waffo_order_id = "pi_r6"
    await db_session.commit()
    return order


# ---------- 运费试算接口带上重量 ----------
async def test_quote_endpoint_applies_weight(client, db_session):
    await _setup_shop(db_session, per_kg=400, free_g=500, weight_g=800)
    r = await client.get("/v1/shop/quote", params={
        "country": "US",
        "product_id": (await db_session.scalar(
            select(Product.id).where(Product.name == "测试杯子"))),
        "qty": 2})
    assert r.status_code == 200, r.text
    d = r.json()
    # 2 件共 1600g，超免重 1100g → 500 + 100 + ceil(400*1100/1000)=440
    assert d["total_weight_g"] == 1600
    assert d["shipping_fee_cents"] == 500 + 100 + 440


# ---------- 商品详情 ----------
async def test_product_detail_endpoint(client, db_session):
    _, product = await _setup_shop(db_session, weight_g=250)
    r = await client.get(f"/v1/shop/products/{product.id}")
    assert r.status_code == 200
    d = r.json()
    assert d["id"] == product.id and d["weight_g"] == 250
    assert d["in_stock"] is True

    assert (await client.get("/v1/shop/products/nope")).status_code == 404

    product.active = False
    await db_session.commit()
    assert (await client.get(
        f"/v1/shop/products/{product.id}")).status_code == 404


# ---------- 发货后仍可申请售后 ----------
@pytest.mark.parametrize("status", ["paid", "shipped", "delivered"])
async def test_refund_request_allowed_after_shipping(client, db_session,
                                                     monkeypatch, status):
    _, product = await _setup_shop(db_session)
    _, h = await _register(client, f"r6buyer-{status}@x.com", f"r6-{status}")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              status=status)
    r = await client.post(f"/v1/shop/orders/{order.id}/refund-request",
                          headers=h, json={"reason": "damaged"})
    assert r.status_code == 200, r.text
    assert r.json()["partial"] is False


async def test_refund_request_rejected_for_cancelled(client, db_session,
                                                     monkeypatch):
    _, product = await _setup_shop(db_session)
    _, h = await _register(client, "r6cancel@x.com", "r6-cancel")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              status="cancelled")
    r = await client.post(f"/v1/shop/orders/{order.id}/refund-request",
                          headers=h, json={"reason": "x"})
    assert r.status_code == 409


# ---------- 部分退款 ----------
async def test_partial_refund_request_and_approval(client, db_session,
                                                   monkeypatch):
    from MAPstore.backend.platform_services import stripe_shop
    _, product = await _setup_shop(db_session)
    _, h = await _register(client, "r6partial@x.com", "r6-partial")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              status="shipped")
    total = order.total_cents

    # 超过订单总额直接拒绝
    r = await client.post(f"/v1/shop/orders/{order.id}/refund-request",
                          headers=h,
                          json={"reason": "x", "amount_cents": total + 1})
    assert r.status_code == 400

    part = total // 3
    r = await client.post(f"/v1/shop/orders/{order.id}/refund-request",
                          headers=h,
                          json={"reason": "one item damaged",
                                "amount_cents": part})
    assert r.status_code == 200, r.text
    assert r.json()["partial"] is True and r.json()["amount_cents"] == part
    rr_id = r.json()["refund_request_id"]

    captured = {}

    async def fake_refund(self, pi, reason="requested_by_customer",
                          amount_cents=0, **kwargs):
        captured["pi"] = pi
        captured["amount"] = amount_cents
        return {"id": "re_partial", "status": "succeeded",
                "amount": amount_cents, "currency": order.currency,
                "payment_intent": pi}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund",
                        fake_refund)

    padm = await _make_admin(client, db_session)
    r = await client.post(f"/v1/platform/refund-requests/{rr_id}/approve",
                          headers=padm)
    assert r.status_code == 200, r.text
    # 按申请金额调用 Stripe，而不是全额
    assert captured["amount"] == part and captured["pi"] == "pi_r6"

    await db_session.refresh(order)
    # B1-4 起部分退款显式标成 partially_refunded，并累计已退金额
    assert order.status == "partially_refunded"
    assert order.refunded_cents == part

    rr = await db_session.get(RefundRequest, rr_id)
    assert rr.status == "approved" and rr.amount_cents == part


async def test_partial_refunds_accumulate_and_block_overdraw(
        client, db_session, monkeypatch):
    """多次部分退款累加，累计超过订单总额必须被拒（防超退资损）。"""
    from MAPstore.backend.platform_services import stripe_shop
    _, product = await _setup_shop(db_session)
    _, h = await _register(client, "r6acc@x.com", "r6-acc")
    order = await _paid_order(client, db_session, monkeypatch, h, product,
                              status="shipped")
    total = order.total_cents

    refund_calls = 0

    async def fake_refund(self, pi, reason="requested_by_customer",
                          amount_cents=0, **kwargs):
        nonlocal refund_calls
        refund_calls += 1
        return {"id": f"re_x_{refund_calls}", "status": "succeeded",
                # A full Stripe refund omits ``amount`` from the request but
                # returns the exact remaining amount in its response.
                "amount": amount_cents or (total - half),
                "currency": order.currency,
                "payment_intent": pi}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund",
                        fake_refund)
    padm = await _make_admin(client, db_session)

    half = total // 2
    r = await client.post(f"/v1/platform/orders/{order.id}/refund",
                          headers=padm, json={"amount_cents": half})
    assert r.status_code == 200, r.text
    assert r.json()["refunded_cents"] == half

    # 再退超过剩余额度 → 400
    r = await client.post(f"/v1/platform/orders/{order.id}/refund",
                          headers=padm,
                          json={"amount_cents": total - half + 1})
    assert r.status_code == 400

    # 退掉剩余部分 → 订单转 refunded
    r = await client.post(f"/v1/platform/orders/{order.id}/refund",
                          headers=padm, json={"amount_cents": total - half})
    assert r.status_code == 200, r.text
    await db_session.refresh(order)
    assert order.status == "refunded" and order.refunded_cents == total

    # 已退完再退 → 409
    r = await client.post(f"/v1/platform/orders/{order.id}/refund",
                          headers=padm)
    assert r.status_code == 409


# ---------- webhook 幂等 ----------
async def test_claim_webhook_event_is_idempotent(db_session):
    from MAPstore.services.shop_order.internal_api import (
        WebhookClaimIn, claim_webhook_event)

    async def claim(provider: str, event_id: str, event_type: str = "") -> bool:
        result = await claim_webhook_event(
            WebhookClaimIn(provider=provider, event_id=event_id,
                           event_type=event_type),
            db_session)
        return bool(result["claimed"])

    assert await claim("stripe_shop", "evt_1",
                       "checkout.session.completed") is True
    # 同一事件重投被数据库唯一键挡下
    assert await claim("stripe_shop", "evt_1",
                       "checkout.session.completed") is False
    # 不同事件 / 不同渠道互不影响
    assert await claim("stripe_shop", "evt_2") is True
    assert await claim("waffo", "evt_1") is True
