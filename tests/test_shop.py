"""跨境商城：商品/运费/下单/支付分流/超时取消/轨迹轮询。"""
import base64
import json
import time
from datetime import datetime, timedelta

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from sqlalchemy import select

from app.domain.models import (Order, Product, Shipment, ShippingZone,
                               Tenant, TrackingEvent, User,
                               PLATFORM_TENANT_SLUG)

pytestmark = pytest.mark.asyncio


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant_name})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session):
    cred, h = await _register(client, "shopboss@x.com", "shop-boss")
    user = await db_session.scalar(select(User).where(
        User.email == cred["email"]))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _ensure_platform_tenant(db_session):
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
        await db_session.commit()
    return pt


async def _setup_shop(db_session, payment_provider="waffo"):
    """建平台租户 + 运费分区 + 商品，返回 (zone, product)。"""
    pt = await _ensure_platform_tenant(db_session)
    zone = ShippingZone(tenant_id=pt.id, name="北美", countries=["US", "CA"],
                        base_fee_cents=500, addl_item_fee_cents=100)
    db_session.add(zone)
    await db_session.flush()
    product = Product(tenant_id=pt.id, name="测试杯子", price_cents=1999,
                      stock=3, zone_id=zone.id, waffo_product_id="PROD_test",
                      payment_provider=payment_provider)
    db_session.add(product)
    await db_session.commit()
    return zone, product


ADDR = {"name": "John", "phone": "123", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}


def _patch_checkout(monkeypatch):
    """拦截 Waffo 收银台：返回伪会话，避免真实外呼与未配置报错。"""
    from app.platform_services import waffo

    def fake_init(self, merchant_id="", private_key_pem="", base_url="",
                  timeout=20.0):
        self.merchant_id = merchant_id or "M_test"
        self.private_key_pem = private_key_pem or "pem"
        self.base_url = base_url or "https://api.waffo.ai"
        self.timeout = timeout

    async def fake(self, product_id, currency, **kw):
        return {"checkoutUrl": "https://pay.example/c",
                "sessionId": "sess-1", "expiresAt": "2026-08-05T00:00:00Z"}
    monkeypatch.setattr(waffo.PancakeClient, "__init__", fake_init)
    monkeypatch.setattr(waffo.PancakeClient, "create_checkout_session", fake)


def _patch_stripe(monkeypatch):
    """拦截 Stripe Checkout：返回伪会话，避免真实外呼。"""
    from app.platform_services import stripe_shop

    def fake_init(self, api_key="", base_url="", timeout=20.0):
        self.api_key = api_key or "sk_test_x"
        self.base_url = base_url or "https://api.stripe.com"
        self.timeout = timeout

    async def fake(self, order_no, currency, items, shipping_fee_cents,
                   **kw):
        return {"id": "cs_test_1", "url": "https://checkout.stripe.test/c"}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__", fake_init)
    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", fake)


# ---------- 权限 ----------
async def test_admin_shop_endpoints_require_padm(client, db_session):
    _, h = await _register(client, "plain@x.com", "plain-t")
    assert (await client.get("/v1/platform/products", headers=h)).status_code == 403
    assert (await client.get("/v1/platform/orders", headers=h)).status_code == 403


# ---------- 商品/分区 CRUD 与运费 ----------
async def test_product_zone_crud_and_quote(client, db_session):
    h = await _make_admin(client, db_session)
    await _ensure_platform_tenant(db_session)
    z = (await client.post("/v1/platform/shipping-zones", headers=h,
                           json={"name": "欧洲", "countries": ["DE", "FR"],
                                 "base_fee_cents": 800,
                                 "addl_item_fee_cents": 200})).json()
    p = (await client.post("/v1/platform/products", headers=h,
                           json={"name": "贴纸", "price_cents": 500, "stock": 10,
                                 "zone_id": z["id"],
                                 "waffo_product_id": "PROD_x"})).json()
    assert p["active"] is True

    # 免登录浏览与试算
    plist = (await client.get("/v1/shop/products")).json()["products"]
    assert any(x["name"] == "贴纸" for x in plist)
    q = (await client.get(
        f"/v1/shop/quote?product_id={p['id']}&country=DE&qty=3")).json()
    assert q["shipping_fee_cents"] == 800 + 200 * 2
    assert q["subtotal_cents"] == 1500

    # 不支持的国家
    r = await client.get(f"/v1/shop/quote?product_id={p['id']}&country=BR&qty=1")
    assert r.status_code == 422

    # 更新与删除保护
    r = await client.put(f"/v1/platform/products/{p['id']}", headers=h,
                         json={"name": "贴纸v2", "price_cents": 600, "stock": 9,
                               "zone_id": z["id"], "waffo_product_id": "PROD_x"})
    assert r.json()["name"] == "贴纸v2"
    assert (await client.delete(
        f"/v1/platform/shipping-zones/{z['id']}", headers=h)).status_code == 409


# ---------- 下单与库存 ----------
async def test_order_flow_and_stock(client, db_session, monkeypatch):
    zone, product = await _setup_shop(db_session)
    _patch_checkout(monkeypatch)
    _, h = await _register(client, "buyer@x.com", "buyer-t")

    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "qty": 2,
                                "address": ADDR})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["checkout_url"].startswith("https://pay.example")
    assert d["total_cents"] == 1999 * 2 + 500 + 100  # 小计 + 首件 + 加件

    # 库存原子扣减：3 - 2 = 1，再买 2 件 → 409
    await db_session.refresh(product)
    assert product.stock == 1
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "qty": 2,
                                "address": ADDR})
    assert r.status_code == 409

    # 我的订单可见，他人不可见
    orders = (await client.get("/v1/shop/orders", headers=h)).json()["orders"]
    assert len(orders) == 1 and orders[0]["status"] == "pending_payment"
    _, h2 = await _register(client, "other@x.com", "other-t")
    assert (await client.get(
        f"/v1/shop/orders/{orders[0]['id']}", headers=h2)).status_code == 404


# ---------- Stripe 渠道（实体商品） ----------
async def test_stripe_order_flow(client, db_session, monkeypatch):
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "sbuyer@x.com", "sbuyer-t")
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "qty": 1,
                                "address": ADDR})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["checkout_url"] == "https://checkout.stripe.test/c"
    assert d["total_cents"] == 1999 + 500
    order = await db_session.scalar(select(Order).where(
        Order.order_no == d["order_no"]))
    assert order.stripe_session_id == "cs_test_1"


def _stripe_sig(secret: str, payload: bytes) -> str:
    import hashlib
    import hmac
    t = str(int(time.time()))
    v1 = hmac.new(secret.encode(), f"{t}.".encode() + payload,
                  hashlib.sha256).hexdigest()
    return f"t={t},v1={v1}"


async def test_stripe_webhook_confirms_order(client, db_session, monkeypatch):
    from app.config import settings
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "spay@x.com", "spay-t")
    d = (await client.post("/v1/shop/orders", headers=h,
                           json={"product_id": product.id, "qty": 1,
                                 "address": ADDR})).json()
    order_no = d["order_no"]

    secret = "whsec_test_secret"
    monkeypatch.setattr(settings, "STRIPE_SHOP_WEBHOOK_SECRET", secret)
    payload = json.dumps({"type": "checkout.session.completed",
                          "data": {"object": {
                              "mode": "payment", "id": "cs_test_1",
                              "payment_intent": "pi_1",
                              "amount_total": d["total_cents"],
                              "metadata": {"order_no": order_no}}}}).encode()
    # 验签失败拒绝
    r = await client.post("/v1/billing/stripe-shop-webhook", content=payload,
                          headers={"Stripe-Signature": "t=1,v1=bad"})
    assert r.status_code == 400
    # 合法签名确认订单
    r = await client.post("/v1/billing/stripe-shop-webhook", content=payload,
                          headers={"Stripe-Signature":
                                   _stripe_sig(secret, payload)})
    assert r.status_code == 200
    order = await db_session.scalar(select(Order).where(
        Order.order_no == order_no))
    await db_session.refresh(order)
    assert order.status == "paid" and order.waffo_order_id == "pi_1"
    # 幂等重放
    r = await client.post("/v1/billing/stripe-shop-webhook", content=payload,
                          headers={"Stripe-Signature":
                                   _stripe_sig(secret, payload)})
    assert r.status_code == 200
    await db_session.refresh(order)
    assert order.status == "paid"


# ---------- webhook SHOP- 分流 ----------
def _keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pub = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return key, pub


def _sig(key, payload: bytes) -> str:
    t = str(int(time.time() * 1000))
    sig = base64.b64encode(key.sign(
        f"{t}.{payload.decode()}".encode(),
        padding.PKCS1v15(), hashes.SHA256())).decode()
    return f"t={t},v1={sig}"


async def test_webhook_shop_branch_confirms_order(client, db_session, monkeypatch):
    from app.api.routes_billing import _SEEN_EVENTS
    from app.config import settings
    _SEEN_EVENTS.clear()
    zone, product = await _setup_shop(db_session)
    _patch_checkout(monkeypatch)
    _, h = await _register(client, "pay@x.com", "pay-t")
    d = (await client.post("/v1/shop/orders", headers=h,
                           json={"product_id": product.id, "qty": 1,
                                 "address": ADDR})).json()
    order_no = d["order_no"]
    assert order_no.startswith("SHOP-")

    key, pub = _keypair()
    monkeypatch.setattr(settings, "WAFFO_PUBLIC_KEY", pub)
    payload = json.dumps({"id": "dlv-shop-1", "eventType": "order.completed",
                          "data": {"orderId": "ORD_w1",
                                   "orderMerchantExternalId": order_no}}).encode()
    r = await client.post("/v1/billing/waffo-webhook", content=payload,
                          headers={"X-Waffo-Signature": _sig(key, payload),
                                   "Content-Type": "application/json"})
    assert r.status_code == 200

    order = await db_session.scalar(select(Order).where(
        Order.order_no == order_no))
    await db_session.refresh(order)
    assert order.status == "paid" and order.waffo_order_id == "ORD_w1"

    # 幂等重放（换 delivery id 也不改变状态/不重复处理）
    payload2 = json.dumps({"id": "dlv-shop-2", "eventType": "order.completed",
                           "data": {"orderId": "ORD_w2",
                                    "orderMerchantExternalId": order_no}}).encode()
    await client.post("/v1/billing/waffo-webhook", content=payload2,
                      headers={"X-Waffo-Signature": _sig(key, payload2),
                               "Content-Type": "application/json"})
    await db_session.refresh(order)
    assert order.status == "paid" and order.waffo_order_id == "ORD_w1"
    _SEEN_EVENTS.clear()


# ---------- 超时取消回补库存 ----------
async def test_cancel_unpaid_restores_stock(client, db_session, monkeypatch):
    from app.scheduling.scheduler import cancel_unpaid_shop_orders
    zone, product = await _setup_shop(db_session)
    _patch_checkout(monkeypatch)
    _, h = await _register(client, "ghost@x.com", "ghost-t")
    await client.post("/v1/shop/orders", headers=h,
                      json={"product_id": product.id, "qty": 2, "address": ADDR})
    await db_session.refresh(product)
    assert product.stock == 1

    # 把订单创建时间拨到 31 分钟前
    order = (await db_session.scalars(select(Order))).all()[0]
    order.created_at = datetime.utcnow() - timedelta(minutes=31)
    await db_session.commit()

    assert await cancel_unpaid_shop_orders() == 1
    await db_session.refresh(product)
    await db_session.refresh(order)
    assert order.status == "cancelled" and product.stock == 3


# ---------- 轨迹轮询 ----------
class FakeTrack17:
    enabled = True
    BATCH_LIMIT = 40
    responses = {}

    async def register(self, tracking_no):
        return "T17-1"

    async def get_track_info(self, numbers):
        return {n: self.responses.get(n, {"status": "", "events": []})
                for n in numbers}


async def test_tracking_poll_dedupe_and_delivered(client, db_session, monkeypatch):
    from app.scheduling import scheduler
    zone, product = await _setup_shop(db_session)
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    buyer = User(email="t@x.com", display_name="t")
    db_session.add(buyer)
    await db_session.flush()
    order = Order(tenant_id=pt.id, user_id=buyer.id, order_no="SHOP-T1",
                  status="shipped", total_cents=100)
    db_session.add(order)
    await db_session.flush()
    shipment = Shipment(tenant_id=pt.id, order_id=order.id,
                        carrier="DHL", tracking_no="LN123", status="shipped")
    db_session.add(shipment)
    await db_session.commit()

    monkeypatch.setattr(scheduler, "Track17Client", FakeTrack17, raising=False)
    monkeypatch.setattr("app.platform_services.tracking17.Track17Client",
                        FakeTrack17)
    FakeTrack17.responses = {"LN123": {
        "status": "intransit",
        "events": [{"occurred_at": "2026-08-01T10:00:00Z",
                    "location": "SZ", "description": "picked up"}]}}
    assert await scheduler.poll_shop_tracking() == 1
    await db_session.refresh(shipment)
    assert shipment.status == "in_transit" and shipment.track17_registered
    evs = (await db_session.scalars(select(TrackingEvent).where(
        TrackingEvent.shipment_id == shipment.id))).all()
    assert len(evs) == 1

    # 重复轮询不产生重复事件
    assert await scheduler.poll_shop_tracking() == 1
    evs = (await db_session.scalars(select(TrackingEvent).where(
        TrackingEvent.shipment_id == shipment.id))).all()
    assert len(evs) == 1

    # 妥投：订单与运单状态同步
    FakeTrack17.responses = {"LN123": {
        "status": "delivered",
        "events": [{"occurred_at": "2026-08-01T10:00:00Z",
                    "location": "SZ", "description": "picked up"},
                   {"occurred_at": "2026-08-04T09:00:00Z",
                    "location": "LA", "description": "delivered"}]}}
    await scheduler.poll_shop_tracking()
    await db_session.refresh(shipment)
    await db_session.refresh(order)
    assert shipment.status == "delivered" and order.status == "delivered"
