"""跨境商城：商品/运费/下单/支付分流/超时取消/轨迹轮询。"""
import base64
import httpx
import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from thor.domain.models import Tenant, User, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order, Shipment, ShippingZone, TrackingEvent, tracking_event_fingerprint

pytestmark = pytest.mark.asyncio
REPO_ROOT = Path(__file__).resolve().parents[2]


async def test_carrier_adapter_selection_and_status_mapping():
    from MAPstore.backend.platform_services.carriers import (
        get_carrier_adapter, normalize_carrier_status)

    assert get_carrier_adapter("DHL") is None
    assert get_carrier_adapter("17TRACK") is not None
    assert get_carrier_adapter("track17") is not None
    assert get_carrier_adapter("17 track") is not None
    mapped = get_carrier_adapter("17track:3011")
    assert mapped is not None and mapped.carrier_code == 3011
    assert get_carrier_adapter("17track:not-a-code") is None
    assert normalize_carrier_status("intransit") == "in_transit"
    assert normalize_carrier_status("Delivered") == "delivered"
    assert normalize_carrier_status("exception") == "exception"
    assert normalize_carrier_status("some-new-status") == "some_new_status"
    assert normalize_carrier_status(None) == ""


@pytest.mark.parametrize(("raw", "expected"), [
    ("InfoReceived", "shipped"),
    ("Pending", "shipped"),
    ("PickedUp", "in_transit"),
    ("AvailableForPickup", "out_for_delivery"),
    ("AttemptFail", "out_for_delivery"),
    ("Undelivered", "exception"),
    ("Alert", "exception"),
    ("Expired", "exception"),
    ("NotFound", "exception"),
    ("DeliveryFailure", "exception"),
    ("intransit", "in_transit"),
    ("out_for_delivery", "out_for_delivery"),
    ("Delivered", "delivered"),
    ("exception", "exception"),
    ("returned", "returned"),
])
async def test_17track_official_status_aliases(raw, expected):
    from MAPstore.backend.platform_services.carriers import normalize_carrier_status

    assert normalize_carrier_status(raw) == expected


async def test_tracking_event_key_distinguishes_location():
    from MAPstore.services.shop_order.tracking_poll import _tracking_event_key

    assert _tracking_event_key("2026-08-05T10:00:00", "arrived", "SZ") != (
        _tracking_event_key("2026-08-05T10:00:00", "arrived", "LA"))


def test_parse_iso_normalizes_timezone_to_utc_naive():
    from MAPstore.services.shop_order.tracking_poll import _parse_iso

    assert _parse_iso("2026-08-05T10:00:00Z") == datetime(
        2026, 8, 5, 10)
    assert _parse_iso("2026-08-05T10:00:00+08:00") == datetime(
        2026, 8, 5, 2)
    assert _parse_iso("2026-08-05T10:00:00Z") != _parse_iso(
        "2026-08-05T10:00:00+08:00")


async def test_tracking_event_fingerprint_includes_all_components():
    base = tracking_event_fingerprint(None, "SZ", "arrived")
    assert base == tracking_event_fingerprint(None, "SZ", "arrived")
    assert base == tracking_event_fingerprint("", "SZ", "arrived")
    assert base != tracking_event_fingerprint(None, "LA", "arrived")
    assert base != tracking_event_fingerprint(None, "SZ", "departed")
    assert base != tracking_event_fingerprint(
        "2026-08-05T10:00:00", "SZ", "arrived")


async def test_track17_adapter_compatibility_without_database(monkeypatch):
    from thor_platform.config import settings
    from MAPstore.backend.platform_services.carriers import (
        CarrierAdapter, RegistrationResult, TrackInfo)
    from MAPstore.backend.platform_services.tracking17 import (
        Track17Adapter, Track17Client, Track17ClientProtocol)

    monkeypatch.setattr(settings, "TRACK17_API_KEY", "")

    class FakeClient:
        enabled = True

        def __init__(self):
            self.registered = []
            self.numbers = None

        async def register(self, tracking_no):
            self.registered.append(tracking_no)
            return None if tracking_no == "already-registered" else "T17-1"

        async def get_track_info(self, numbers):
            self.numbers = numbers
            return {"LN123": {
                "status": "Delivered",
                "events": [{"occurred_at": "2026-08-04T09:00:00Z"}],
            }}

    fake = FakeClient()
    assert isinstance(fake, Track17ClientProtocol)
    assert CarrierAdapter.BATCH_LIMIT == 40
    adapter = Track17Adapter(fake)
    assert adapter.BATCH_LIMIT == 40
    registered = await adapter.register("LN123")
    assert registered == RegistrationResult(
        registered=True, tracking_number="T17-1")
    idempotent = await adapter.register("already-registered")
    assert idempotent == RegistrationResult()
    assert fake.registered == ["LN123", "already-registered"]
    result = await adapter.get_track_info(["LN123"])
    assert fake.numbers == ["LN123"]
    assert isinstance(result["LN123"], TrackInfo)
    assert result["LN123"].status == "delivered"
    assert result["LN123"].events[0]["occurred_at"] == "2026-08-04T09:00:00Z"

    no_key = Track17Adapter(Track17Client(api_key=""))
    assert no_key.enabled is False
    assert await no_key.register("LN123") == RegistrationResult()
    assert await no_key.get_track_info(["LN123"]) == {}

    class DisabledFakeClient:
        enabled = False

        async def register(self, tracking_no):
            return None

        async def get_track_info(self, numbers):
            return {}

    disabled = Track17Adapter(DisabledFakeClient())
    assert disabled.enabled is False
    assert await disabled.register("LN123") == RegistrationResult()
    assert await disabled.get_track_info(["LN123"]) == {}


async def test_track17_adapter_exposes_idempotent_registration(monkeypatch):
    from MAPstore.backend.platform_services.carriers import RegistrationResult
    from MAPstore.backend.platform_services.tracking17 import (
        Track17Adapter, Track17Client, Track17Error)

    client = Track17Client(api_key="test-key")

    async def already_registered(path, body):
        raise Track17Error(-18019904, "already registered")

    monkeypatch.setattr(client, "_post", already_registered)
    adapter = Track17Adapter(client)
    assert await adapter.register("LN123") == RegistrationResult(registered=True)


async def test_track17_mapped_carrier_code_is_sent_to_register_and_track(monkeypatch):
    from MAPstore.backend.platform_services.carriers import RegistrationResult
    from MAPstore.backend.platform_services.tracking17 import (
        Track17Adapter, Track17Client)

    client = Track17Client(api_key="test-key")
    requests = []

    async def fake_post(path, body):
        requests.append((path, body))
        if path == "/register":
            return {"accepted": [{"number": "LN123", "carrier": 3011}]}
        return {"accepted": [{
            "number": "LN123", "carrier": 3011,
            "track_info": {"latest_status": {"status": "Delivered"},
                           "tracking": {"providers": []}},
        }]}

    monkeypatch.setattr(client, "_post", fake_post)
    adapter = Track17Adapter(client, carrier_code=3011)
    assert await adapter.register("LN123") == RegistrationResult(registered=True)
    result = await adapter.get_track_info(["LN123"])
    assert result["LN123"].status == "delivered"
    assert requests == [
        ("/register", [{"number": "LN123", "carrier": 3011}]),
        ("/gettrackinfo", [{"number": "LN123", "carrier": 3011}]),
    ]


async def test_track17_carrier_catalog_normalization():
    from MAPstore.backend.platform_services.tracking17 import (
        parse_track17_carrier_catalog)

    rows = parse_track17_carrier_catalog([
        {"key": 3011, "_name": "China Post", "_name_zh-cn": "中国邮政",
         "_country_iso": "cn", "_url": "https://example.test/track"},
        {"key": "3011", "_name": "duplicate"},
        {"key": "bad", "_name": "ignored"},
    ])
    assert rows == [{
        "provider_code": 3011, "name": "中国邮政", "name_en": "China Post",
        "country_iso": "CN", "homepage": "https://example.test/track",
    }]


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
    from thor.platform.infra import waffo

    def fake_init(self, merchant_id="", private_key_pem="", base_url="",
                  timeout=20.0):
        self.merchant_id = merchant_id or "M_test"
        self.private_key_pem = private_key_pem or "pem"
        self.base_url = base_url or "https://api.waffo.ai"
        self.timeout = timeout

    async def fake(self, product_id, currency, **kw):
        return {"checkoutUrl": "https://pay.example/c",
                "sessionId": "sess-1", "expiresAt": "2026-08-05T00:00:00Z"}

    async def fake_product(self, product_id):
        return {"id": product_id, "status": "active"}

    monkeypatch.setattr(waffo.PancakeClient, "__init__", fake_init)
    monkeypatch.setattr(waffo.PancakeClient, "get_onetime_product", fake_product)
    monkeypatch.setattr(waffo.PancakeClient, "create_checkout_session", fake)


def _patch_stripe(monkeypatch):
    """拦截 Stripe Checkout：返回伪会话，避免真实外呼。"""
    from MAPstore.backend.platform_services import stripe_shop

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
                                 "addl_item_fee_cents": 200,
                                 "free_shipping_threshold_cents": 2000,
                                 "free_shipping_max_weight_g": 2000,
                                 "handling_business_days": 2,
                                 "transit_min_business_days": 11,
                                 "transit_max_business_days": 20})).json()
    p = (await client.post("/v1/platform/products", headers=h,
                           json={"name": "贴纸", "price_cents": 500, "stock": 10,
                                 "zone_id": z["id"], "category_id": "c1",
                                 "waffo_product_id": "PROD_x"})).json()
    assert p["active"] is True

    # 免登录浏览与试算
    plist = (await client.get("/v1/shop/products")).json()["products"]
    assert any(x["name"] == "贴纸" for x in plist)
    q = (await client.get(
        f"/v1/shop/quote?product_id={p['id']}&country=DE&qty=3")).json()
    assert q["shipping_fee_cents"] == 800 + 200 * 2
    assert q["subtotal_cents"] == 1500
    assert q["service_level"] == "tracked_standard"
    assert (q["eta_min_business_days"], q["eta_max_business_days"]) == (13, 22)
    assert q["zone_details"]["free_shipping_threshold_cents"] == 2000
    free_q = (await client.get(
        f"/v1/shop/quote?product_id={p['id']}&country=DE&qty=4")).json()
    assert free_q["shipping_fee_cents"] == 0

    listed = (await client.get("/v1/platform/shipping-zones", headers=h)).json()
    listed_zone = next(item for item in listed["zones"] if item["id"] == z["id"])
    assert listed_zone["eta_min_business_days"] == 13
    assert listed_zone["free_shipping_max_weight_g"] == 2000

    invalid = await client.put(
        f"/v1/platform/shipping-zones/{z['id']}", headers=h,
        json={"transit_min_business_days": 21, "transit_max_business_days": 20})
    assert invalid.status_code == 422
    empty_country_zone = await client.post(
        "/v1/platform/shipping-zones", headers=h,
        json={"name": "placeholder", "countries": []})
    assert empty_country_zone.status_code == 422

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
    assert orders[0]["shipment_status"] is None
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
    from thor_platform.config import settings
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "spay@x.com", "spay-t")
    d = (await client.post("/v1/shop/orders", headers=h,
                           json={"product_id": product.id, "qty": 1,
                                 "address": ADDR})).json()
    order_no = d["order_no"]

    secret = "whsec_test_secret"
    monkeypatch.setattr(settings, "STRIPE_SHOP_WEBHOOK_SECRET", secret)
    payload = json.dumps({"id": "evt_checkout_completed_1",
                          "type": "checkout.session.completed",
                          "data": {"object": {
                              "mode": "payment", "id": "cs_test_1",
                              "payment_intent": "pi_1",
                              "payment_status": "paid",
                              "amount_total": d["total_cents"],
                              "currency": "usd",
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
    from thor_platform.config import settings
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


# ---------- 超时取消回补库存 ----------
async def test_cancel_unpaid_restores_stock(client, db_session, monkeypatch):
    from thor.platform.infra.service_client import StockAdjustResult, catalog_client
    from MAPstore.services.shop_order.maintenance import cancel_unpaid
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

    async def adjust_stock(lines, *, release=False, **kwargs):
        assert release is True
        for line in lines:
            row = await db_session.get(Product, line["product_id"])
            row.stock += int(line["qty"])
        return StockAdjustResult({"ok": True})

    # Catalog 是独立 owner；这里用 RPC contract fake 避免 SQLite 单文件
    # 在 Order 事务持锁时再开 Catalog ASGI 会话造成假死锁。
    monkeypatch.setattr(catalog_client, "adjust_stock", adjust_stock)

    result = await cancel_unpaid(
        db_session, (datetime.utcnow() - timedelta(minutes=30)).isoformat())
    assert result["cancelled"] == 1
    await db_session.refresh(product)
    await db_session.refresh(order)
    assert order.status == "cancelled" and product.stock == 3


# ---------- 轨迹轮询 ----------
class FakeTrack17:
    enabled = True
    BATCH_LIMIT = 40

    def __init__(self):
        self.responses = {}
        self.register_calls = []

    async def register(self, tracking_no):
        self.register_calls.append(tracking_no)
        from MAPstore.backend.platform_services.carriers import RegistrationResult
        return RegistrationResult(registered=True)

    async def get_track_info(self, numbers):
        return {n: self.responses.get(n, {"status": "", "events": []})
                for n in numbers}


async def test_tracking_event_duplicate_is_rejected_by_database(
        db_session):
    zone, product = await _setup_shop(db_session)
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    buyer = User(email="event-unique@x.com", display_name="event")
    db_session.add(buyer)
    await db_session.flush()
    order = Order(tenant_id=pt.id, user_id=buyer.id, order_no="SHOP-EVENT",
                  status="shipped", total_cents=100)
    db_session.add(order)
    await db_session.flush()
    shipment = Shipment(tenant_id=pt.id, order_id=order.id,
                        carrier="17TRACK", tracking_no="EVT-1",
                        status="shipped")
    db_session.add(shipment)
    await db_session.flush()
    fingerprint = tracking_event_fingerprint(
        None, "SZ", "arrived")
    db_session.add_all([
        TrackingEvent(tenant_id=pt.id, shipment_id=shipment.id,
                      occurred_at=None, location="SZ", description="arrived",
                      event_fingerprint=fingerprint),
        TrackingEvent(tenant_id=pt.id, shipment_id=shipment.id,
                      occurred_at=None, location="SZ", description="arrived",
                      event_fingerprint=fingerprint)])
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()
    assert await db_session.scalar(select(TrackingEvent.id).where(
        TrackingEvent.shipment_id == shipment.id)) is None


async def test_scheduler_persists_events_differing_by_time_location_description(
        db_session):
    from MAPstore.services.shop_order.tracking_poll import _append_tracking_events

    zone, product = await _setup_shop(db_session)
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    buyer = User(email="event-components@x.com", display_name="event")
    db_session.add(buyer)
    await db_session.flush()
    order = Order(tenant_id=pt.id, user_id=buyer.id,
                  order_no="SHOP-EVENT-COMPONENTS",
                  status="shipped", total_cents=100)
    db_session.add(order)
    await db_session.flush()
    shipment = Shipment(tenant_id=pt.id, order_id=order.id,
                        carrier="17TRACK", tracking_no="EVT-2",
                        status="shipped")
    db_session.add(shipment)
    await db_session.flush()

    events = [
        {"occurred_at": "2026-08-05T10:00:00Z",
         "location": "SZ", "description": "arrived"},
        {"occurred_at": "2026-08-05T10:00:00Z",
         "location": "LA", "description": "arrived"},
        {"occurred_at": "2026-08-05T11:00:00Z",
         "location": "SZ", "description": "departed"},
    ]
    assert await _append_tracking_events(db_session, shipment, events)
    await db_session.commit()
    rows = (await db_session.scalars(select(TrackingEvent).where(
        TrackingEvent.shipment_id == shipment.id))).all()
    assert len(rows) == 3


async def test_tracking_poll_prefers_registered_number_and_continues_after_batch_error(
        client, db_session, monkeypatch):
    from MAPstore.services.shop_order import tracking_poll as scheduler
    from MAPstore.backend.platform_services.carriers import RegistrationResult, TrackInfo

    zone, product = await _setup_shop(db_session)
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    buyer = User(email="batch@x.com", display_name="batch")
    db_session.add(buyer)
    await db_session.flush()
    order = Order(tenant_id=pt.id, user_id=buyer.id, order_no="SHOP-BATCH",
                  status="shipped", total_cents=100)
    db_session.add(order)
    await db_session.flush()
    order2 = Order(tenant_id=pt.id, user_id=buyer.id, order_no="SHOP-BATCH-2",
                   status="shipped", total_cents=100)
    db_session.add(order2)
    await db_session.flush()
    first = Shipment(tenant_id=pt.id, order_id=order.id, carrier="17TRACK",
                     tracking_no="LN1", track17_num="REG1",
                     track17_registered=True, status="shipped")
    second = Shipment(tenant_id=pt.id, order_id=order2.id,
                      carrier="17TRACK", tracking_no="LN2", status="shipped")
    db_session.add_all([first, second])
    await db_session.commit()

    class BatchAdapter:
        enabled = True
        BATCH_LIMIT = 1

        def __init__(self):
            self.queries = []
            self.registrations = []

        async def register(self, tracking_no):
            self.registrations.append(tracking_no)
            return RegistrationResult(registered=True,
                                      tracking_number="REG2")

        async def get_track_info(self, numbers):
            self.queries.append(numbers)
            if numbers == ["REG1"]:
                raise RuntimeError("one batch failed")
            return {numbers[0]: TrackInfo(
                status="intransit",
                events=[None, {"occurred_at": "2026-08-05T10:00:00Z",
                               "location": "SZ", "description": "arrived"}])}

    adapter = BatchAdapter()
    factory_calls = []
    monkeypatch.setattr(scheduler, "get_carrier_adapter",
                        lambda carrier: (factory_calls.append(carrier) or adapter)
                        if carrier == "17TRACK" else None,
                        raising=False)
    assert await scheduler.poll_shop_tracking() == 1
    assert factory_calls == ["17TRACK"]
    assert adapter.queries == [["REG1"], ["REG2"]]
    assert adapter.registrations == ["LN2"]
    events = (await db_session.scalars(select(TrackingEvent).where(
        TrackingEvent.shipment_id == second.id))).all()
    assert len(events) == 1


async def test_tracking_poll_dedupe_and_delivered(client, db_session, monkeypatch):
    from MAPstore.services.shop_order import tracking_poll as scheduler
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
                        carrier="17TRACK", tracking_no="LN123", status="shipped")
    db_session.add(shipment)
    await db_session.commit()

    adapter = FakeTrack17()
    monkeypatch.setattr(scheduler, "get_carrier_adapter",
                        lambda carrier: adapter if carrier == "17TRACK"
                        else None)
    adapter.responses = {"LN123": {
        "status": "intransit",
        "events": [{"occurred_at": "2026-08-01T10:00:00Z",
                    "location": "SZ", "description": "picked up"},
                   {"occurred_at": "2026-08-02T10:00:00Z",
                    "location": "LA", "description": "in transit"}]}}
    assert await scheduler.poll_shop_tracking() == 1
    await db_session.refresh(shipment)
    assert shipment.status == "in_transit" and shipment.track17_registered
    assert adapter.register_calls == ["LN123"]
    evs = (await db_session.scalars(select(TrackingEvent).where(
        TrackingEvent.shipment_id == shipment.id))).all()
    assert len(evs) == 2

    # out_for_delivery 仍需继续轮询，直到后续妥投。
    adapter.responses = {"LN123": {
        "status": "out_for_delivery", "events": []}}
    assert await scheduler.poll_shop_tracking() == 1
    await db_session.refresh(shipment)
    assert shipment.status == "out_for_delivery"

    # 重复轮询不产生重复事件
    assert await scheduler.poll_shop_tracking() == 1
    assert adapter.register_calls == ["LN123"]
    evs = (await db_session.scalars(select(TrackingEvent).where(
        TrackingEvent.shipment_id == shipment.id))).all()
    assert len(evs) == 2

    # 空事件也应安全处理，不复用未绑定的 ev。
    adapter.responses = {"LN123": {"status": "intransit", "events": []}}
    assert await scheduler.poll_shop_tracking() == 1
    evs = (await db_session.scalars(select(TrackingEvent).where(
        TrackingEvent.shipment_id == shipment.id))).all()
    assert len(evs) == 2

    # 妥投：订单与运单状态同步
    adapter.responses = {"LN123": {
        "status": "delivered",
        "events": [{"occurred_at": "2026-08-01T10:00:00Z",
                    "location": "SZ", "description": "picked up"},
                   {"occurred_at": "2026-08-04T09:00:00Z",
                    "location": "LA", "description": "delivered"}]}}
    await scheduler.poll_shop_tracking()
    await db_session.refresh(shipment)
    await db_session.refresh(order)
    assert shipment.status == "delivered" and order.status == "delivered"


async def test_tracking_status_is_normalized_and_never_rolls_back_delivery(
        db_session):
    from MAPstore.services.shop_order.tracking_poll import _apply_tracking_status

    order = Order(tenant_id="tenant", user_id="buyer",
                  order_no="SHOP-STATUS", status="shipped", total_cents=100)
    db_session.add(order)
    await db_session.flush()
    shipment = Shipment(tenant_id="tenant", order_id=order.id,
                        carrier="17TRACK", tracking_no="STATUS-1",
                        status="shipped")
    db_session.add(shipment)
    await db_session.flush()

    _apply_tracking_status(shipment, order, "InTransit")
    assert shipment.status == "in_transit" and order.status == "shipped"
    _apply_tracking_status(shipment, order, "out_for_delivery")
    assert shipment.status == "out_for_delivery"
    _apply_tracking_status(shipment, order, "in_transit")
    assert shipment.status == "out_for_delivery"
    _apply_tracking_status(shipment, order, "shipped")
    assert shipment.status == "out_for_delivery"
    _apply_tracking_status(shipment, order, "delivery_failed")
    assert shipment.status == "exception" and order.status == "shipped"
    _apply_tracking_status(shipment, order, "delivered")
    assert shipment.status == "exception" and order.status == "shipped"
    # exception 是终态；妥投响应不得修改运单或订单。
    shipment.status = "shipped"
    shipment.delivered_at = None
    order.status = "shipped"
    _apply_tracking_status(shipment, order, "Delivered")
    delivered_at = shipment.delivered_at
    assert shipment.status == "delivered"
    assert order.status == "delivered" and delivered_at is not None
    _apply_tracking_status(shipment, order, "intransit")
    assert shipment.status == "delivered" and order.status == "delivered"

    for order_status in ("cancelled", "refunded"):
        order.status = order_status
        shipment.status = "shipped"
        shipment.delivered_at = None
        _apply_tracking_status(shipment, order, "delivered")
        assert order.status == order_status
        assert shipment.status == "delivered"

    shipment.status = "exception"
    _apply_tracking_status(shipment, order, "in_transit")
    assert shipment.status == "exception"
    order.status = "shipped"
    shipment.status = "shipped"
    _apply_tracking_status(shipment, order, "returned")
    assert shipment.status == "returned"
    _apply_tracking_status(shipment, order, "delivered")
    assert shipment.status == "returned" and order.status == "shipped"
    _apply_tracking_status(shipment, order, "shipped")
    assert shipment.status == "returned"


async def test_stale_tracking_response_preserves_terminal_rows(db_session):
    from MAPstore.services.shop_order.tracking_poll import _apply_tracking_status

    order = Order(tenant_id="tenant", user_id="buyer",
                  order_no="SHOP-STALE", status="delivered", total_cents=100)
    db_session.add(order)
    await db_session.flush()
    shipment = Shipment(tenant_id="tenant", order_id=order.id,
                        carrier="17TRACK", tracking_no="STALE-1",
                        status="delivered")
    db_session.add(shipment)
    await db_session.flush()

    # 模拟旧轮询响应在新妥投结果之后写回。
    _apply_tracking_status(shipment, order, "out_for_delivery")
    assert shipment.status == "delivered"
    assert order.status == "delivered"

    for terminal in ("exception", "returned"):
        shipment.status = terminal
        order.status = "delivered"
        _apply_tracking_status(shipment, order, "delivered")
        assert shipment.status == terminal
        assert order.status == "delivered"


def test_tracking_writeback_uses_row_locks():
    source = (REPO_ROOT / "MAPstore/services/shop_order/tracking_poll.py").read_text(
        encoding="utf-8")
    assert source.count(".with_for_update()") >= 2


async def test_tracking_poll_skips_bad_event_without_blocking_batch(
        client, db_session, monkeypatch):
    from thor_platform.config import settings
    from MAPstore.services.shop_order import tracking_poll as scheduler
    from MAPstore.backend.platform_services.carriers import RegistrationResult, TrackInfo

    order = Order(tenant_id="tenant", user_id="buyer", order_no="SHOP-BAD-EVENT",
                  status="shipped", total_cents=100)
    db_session.add(order)
    await db_session.flush()
    shipment = Shipment(tenant_id="tenant", order_id=order.id,
                        carrier="17TRACK", tracking_no="BAD-EVENT",
                        status="shipped")
    db_session.add(shipment)
    await db_session.flush()

    class Adapter:
        enabled = True
        BATCH_LIMIT = 40

        def __init__(self):
            self.queries = []

        async def register(self, tracking_no):
            return RegistrationResult(registered=True)

        async def get_track_info(self, numbers):
            self.queries.append(numbers)
            return {numbers[0]: TrackInfo(
                status="in_transit",
                events=[None, {"occurred_at": "not-a-time", "location": "SZ"},
                        {"occurred_at": "2026-08-05T10:00:00Z",
                         "description": "arrived"}])}

    adapter = Adapter()
    monkeypatch.setattr(settings, "TRACK17_API_KEY", "")
    monkeypatch.setattr(scheduler, "get_carrier_adapter",
                        lambda carrier: adapter)
    # poll_shop_tracking 使用独立会话，先提交待轮询运单。
    await db_session.commit()
    assert await scheduler.poll_shop_tracking() == 1
    assert adapter.queries == [["BAD-EVENT"]]
    events = (await db_session.scalars(select(TrackingEvent).where(
        TrackingEvent.shipment_id == shipment.id))).all()
    assert len(events) == 2
    assert any(event.occurred_at is None for event in events)


async def test_order_detail_and_admin_tracking_allow_missing_values(
        client, db_session):
    await _setup_shop(db_session)
    _, buyer_headers = await _register(client, "nulls@x.com", "nulls")
    order = Order(tenant_id=(await db_session.scalar(
        select(Tenant).where(Tenant.slug == PLATFORM_TENANT_SLUG))).id,
        user_id=(await db_session.scalar(
            select(User).where(User.email == "nulls@x.com"))).id,
        order_no="SHOP-NULLS", status="shipped", total_cents=100)
    db_session.add(order)
    await db_session.flush()
    shipment = Shipment(tenant_id=order.tenant_id, order_id=order.id,
                        carrier="", tracking_no="", status="shipped")
    db_session.add(shipment)
    await db_session.flush()
    db_session.add(TrackingEvent(tenant_id=order.tenant_id,
                                 shipment_id=shipment.id,
                                 occurred_at=None, location="",
                                 description="",
                                 event_fingerprint="null-event"))
    await db_session.commit()

    detail = await client.get(f"/v1/shop/orders/{order.id}",
                               headers=buyer_headers)
    assert detail.status_code == 200
    assert detail.json()["shipment"]["shipped_at"] is not None
    assert detail.json()["shipment"]["events"][0]["occurred_at"] is None

    admin_headers = await _make_admin(client, db_session)
    tracking = await client.get(
        f"/v1/platform/shipments/{shipment.id}/tracking",
        headers=admin_headers)
    assert tracking.status_code == 200
    assert tracking.json()["events"][0]["occurred_at"] is None


async def test_admin_tracking_serializes_nullable_shipment_times():
    from MAPstore.services.shop_order.erp_internal_api import shipment_tracking

    shipment = SimpleNamespace(
        id="shipment-1", tenant_id="tenant-1", order_id="order-1",
        warehouse_id=None, carrier=None, tracking_no=None, track17_num=None,
        status=None,
        track17_registered=None, shipped_at=None, delivered_at=None)
    event = SimpleNamespace(
        id="event-1", occurred_at=None, location=None, description=None,
        event_fingerprint="event-fingerprint")

    class Result:
        def all(self):
            return [event]

    class DB:
        async def scalar(self, query):
            return shipment

        async def scalars(self, query):
            return Result()

    result = await shipment_tracking(
        "shipment-1", tenant_id="tenant-1", db=DB())
    assert result["shipment"]["shipped_at"] is None
    assert result["shipment"]["delivered_at"] is None
    assert result["events"][0]["occurred_at"] is None


async def test_buyer_detail_serializes_historical_null_shipped_at():
    from MAPstore.services.shop_order.api import order_detail

    order = SimpleNamespace(
        id="order-1", user_id="buyer-1", order_no="SHOP-HISTORICAL",
        status="shipped", currency="USD", subtotal_cents=100,
        shipping_fee_cents=0, discount_cents=0, coupon_code="",
        total_cents=100, address={}, paid_at=None,
        created_at=datetime(2026, 8, 5, 10))
    shipment = SimpleNamespace(
        id="shipment-historical", carrier="17TRACK",
        tracking_no="HIST-1", status="shipped",
        shipped_at=None, delivered_at=None)

    class Result:
        def __init__(self, rows):
            self.rows = rows

        def all(self):
            return self.rows

    class DB:
        """按查询实体分派，不按调用次序。

        次序型假 DB 会在任何一次查询重排时假失败，而重排通常是无害的——
        B2-2 把运单查询从 scalar 改成 scalars 就绊倒过它一次。
        """

        rows = {"OrderItem": [], "Shipment": [shipment],
                "TrackingEvent": [], "ShipmentItem": []}

        async def get(self, model, object_id):
            return order

        async def scalars(self, query):
            entity = query.column_descriptions[0]["entity"]
            return Result(self.rows.get(entity.__name__, []))

        async def scalar(self, query):
            return None                      # 无退款申请

    result = await order_detail(
        "order-1", auth=SimpleNamespace(user_id="buyer-1"), db=DB())
    assert result["shipment"]["shipped_at"] is None
    assert result["shipment"]["delivered_at"] is None
    # B2-2：复数字段是新契约，单数字段保留指向最近一条
    assert len(result["shipments"]) == 1
    assert result["shipments"][0]["shipped_at"] is None


def test_shop_status_copy_and_empty_tracking_copy():
    """新前台由 MAPstore provider 提供文案，旧版静态商城不再参与渲染。"""
    source = REPO_ROOT / "MAPstore/webfront/apps/shopfront/src/pages/shop.tsx"
    text = source.read_text(encoding="utf-8")
    assert "useI18n" in text
    assert 't("product.shipping")' in text
    assert 't("product.reviews")' in text


# ---------- 免登录配送国家清单 ----------
async def test_zones_public_endpoint(client, db_session):
    await _setup_shop(db_session)
    r = await client.get("/v1/shop/zones")
    assert r.status_code == 200
    zones = r.json()["zones"]
    assert zones[0]["countries"] == ["US", "CA"]
    assert zones[0]["base_fee_cents"] == 500


# ---------- 买家取消与继续支付 ----------
async def test_buyer_cancel_restores_stock(client, db_session, monkeypatch):
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "cbuyer@x.com", "cbuyer-t")
    d = (await client.post("/v1/shop/orders", headers=h,
                           json={"product_id": product.id, "qty": 2,
                                 "address": ADDR})).json()
    await db_session.refresh(product)
    assert product.stock == 1
    oid = (await db_session.scalar(select(Order).where(
        Order.order_no == d["order_no"]))).id

    # 他人不可取消
    _, h2 = await _register(client, "cbuyer2@x.com", "cbuyer2-t")
    assert (await client.post(
        f"/v1/shop/orders/{oid}/cancel", headers=h2)).status_code == 404
    # 本人取消 → 回补库存
    r = await client.post(f"/v1/shop/orders/{oid}/cancel", headers=h)
    assert r.status_code == 200
    await db_session.refresh(product)
    assert product.stock == 3
    # 重复取消 409
    assert (await client.post(
        f"/v1/shop/orders/{oid}/cancel", headers=h)).status_code == 409


async def test_resume_pay_reuse_and_rebuild(client, db_session, monkeypatch):
    from MAPstore.backend.platform_services import stripe_shop
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "rbuyer@x.com", "rbuyer-t")
    d = (await client.post("/v1/shop/orders", headers=h,
                           json={"product_id": product.id, "qty": 1,
                                 "address": ADDR})).json()
    oid = (await db_session.scalar(select(Order).where(
        Order.order_no == d["order_no"]))).id

    # 会话仍 open → 复用原 url
    async def open_session(self, sid):
        return {"status": "open", "url": "https://checkout.stripe.test/c"}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "get_session",
                        open_session)
    r = await client.post(f"/v1/shop/orders/{oid}/pay", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["checkout_url"] == "https://checkout.stripe.test/c"
    assert body["paid"] is False

    # 会话已失效 → 重建新会话
    async def expired_session(self, sid):
        return {"status": "expired"}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "get_session",
                        expired_session)
    r = await client.post(f"/v1/shop/orders/{oid}/pay", headers=h)
    assert r.status_code == 200
    assert r.json()["checkout_url"] == "https://checkout.stripe.test/c"
    order = await db_session.get(Order, oid)
    await db_session.refresh(order)
    assert order.stripe_session_id == "cs_test_1"

    # Stripe 已收款但 webhook 未落地 → 直接对账置 paid
    async def paid_session(self, sid):
        return {"payment_status": "paid", "payment_intent": "pi_r1",
                "amount_total": 2499, "currency": "usd"}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "get_session",
                        paid_session)
    r = await client.post(f"/v1/shop/orders/{oid}/pay", headers=h)
    assert r.json()["paid"] is True
    await db_session.refresh(order)
    assert order.status == "paid" and order.waffo_order_id == "pi_r1"


async def test_resume_pay_rejects_paid_session_money_mismatch(
        client, db_session, monkeypatch):
    """Provider lookup is not a weaker alternative to webhook verification."""
    from MAPstore.backend.platform_services import stripe_shop

    _zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    _, headers = await _register(client, "mismatch@x.com", "mismatch-t")
    placed = (await client.post(
        "/v1/shop/orders", headers=headers,
        json={"product_id": product.id, "qty": 1, "address": ADDR})).json()
    order = await db_session.scalar(select(Order).where(
        Order.order_no == placed["order_no"]))

    async def mismatched_session(self, sid):
        return {"payment_status": "paid", "payment_intent": "pi_wrong",
                "amount_total": order.total_cents - 1,
                "currency": order.currency.lower()}

    monkeypatch.setattr(stripe_shop.StripeShopClient, "get_session",
                        mismatched_session)
    response = await client.post(f"/v1/shop/orders/{order.id}/pay",
                                 headers=headers)
    assert response.status_code == 502
    await db_session.refresh(order)
    assert order.status == "pending_payment"
    assert not order.payment_ref


# ---------- webhook 复活（已取消订单又收到付款） ----------
async def test_webhook_revive_cancelled_order(client, db_session, monkeypatch):
    from thor_platform.config import settings
    from MAPstore.backend.platform_services import stripe_shop
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    buyer = User(email="rev@x.com", display_name="rev")
    db_session.add(buyer)
    await db_session.flush()
    order = Order(tenant_id=pt.id, user_id=buyer.id, order_no="SHOP-REV1",
                  status="cancelled", currency="USD", subtotal_cents=1999,
                  shipping_fee_cents=500, total_cents=2499, address=ADDR)
    db_session.add(order)
    await db_session.flush()
    from MAPstore.backend.domain.commerce_order_models import OrderItem
    db_session.add(OrderItem(tenant_id=pt.id, order_id=order.id,
                             product_id=product.id, product_name=product.name,
                             unit_price_cents=1999, qty=1))
    await db_session.commit()

    # 库存充足 → 复活为 paid 并重新扣库存
    async with httpx.AsyncClient() as owner_client:
        response = await owner_client.post(
            "http://shop-order/internal/orders/payment/confirm",
            headers={"x-internal-token": settings.INTERNAL_TOKEN},
            json={"order_no": "SHOP-REV1", "payment_ref": "pi_rev",
                  "tenant_id": pt.id})
    assert response.status_code == 200, response.text
    assert response.json() == {"found": True}
    await db_session.refresh(order)
    await db_session.refresh(product)
    assert order.status == "paid" and product.stock == 2

    # 库存不足（买光）→ 自动退款置 refunded
    product.stock = 0
    order2 = Order(
        tenant_id=pt.id, user_id=buyer.id, order_no="SHOP-REV2",
        status="cancelled", currency="USD", subtotal_cents=1999,
        shipping_fee_cents=500, total_cents=2499, address=ADDR)
    db_session.add(order2)
    await db_session.flush()
    db_session.add(OrderItem(
        tenant_id=pt.id, order_id=order2.id, product_id=product.id,
        product_name=product.name, unit_price_cents=1999, qty=1))
    await db_session.commit()
    calls = []

    def fake_init(self, api_key="", base_url="", timeout=20.0):
        self.api_key = "sk_test_x"

    async def fake_refund(self, pi, **kw):
        calls.append((pi, kw.get("idempotency_key", "")))
        return {"id": "re_1", "status": "succeeded",
                "amount": order2.total_cents, "currency": order2.currency,
                "payment_intent": pi}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__", fake_init)
    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund",
                        fake_refund)
    async with httpx.AsyncClient() as owner_client:
        response = await owner_client.post(
            "http://shop-order/internal/orders/payment/confirm",
            headers={"x-internal-token": settings.INTERNAL_TOKEN},
            json={"order_no": "SHOP-REV2", "payment_ref": "pi_rev2",
                  "tenant_id": pt.id})
    assert response.status_code == 200, response.text
    assert response.json() == {"found": True}
    await db_session.refresh(order2)
    assert order2.status == "refunded"
    assert calls[0][0] == "pi_rev2"
    assert calls[0][1].startswith("map-refund-")


# ---------- 超时取消预检（Stripe 已支付不取消） ----------
async def test_cancel_unpaid_precheck(client, db_session, monkeypatch):
    from MAPstore.backend.platform_services import payment
    from MAPstore.services.shop_order.maintenance import cancel_unpaid
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    buyer = User(email="pre@x.com", display_name="pre")
    db_session.add(buyer)
    await db_session.flush()
    old = datetime.utcnow() - timedelta(minutes=31)
    o_paid = Order(tenant_id=pt.id, user_id=buyer.id, order_no="SHOP-PRE1",
                   status="pending_payment", currency="USD",
                   subtotal_cents=1999, shipping_fee_cents=500,
                   total_cents=2499, address=ADDR, created_at=old,
                   stripe_session_id="cs_paid")
    o_skip = Order(tenant_id=pt.id, user_id=buyer.id, order_no="SHOP-PRE2",
                   status="pending_payment", currency="USD",
                   subtotal_cents=1999, shipping_fee_cents=500,
                   total_cents=2499, address=ADDR, created_at=old,
                   stripe_session_id="cs_err")
    db_session.add_all([o_paid, o_skip])
    await db_session.flush()
    from MAPstore.backend.domain.commerce_order_models import OrderItem
    db_session.add(OrderItem(tenant_id=pt.id, order_id=o_paid.id,
                             product_id=product.id, product_name=product.name,
                             unit_price_cents=1999, qty=1))
    await db_session.commit()

    class FakeAcquirer:
        async def retrieve(self, sid):
            if sid == "cs_paid":
                return {"payment_status": "paid", "payment_intent": "pi_pre",
                        "amount_total": 2499, "currency": "usd"}
            raise payment.PaymentError("network down")

    async def fake_provider(db, provider):
        return FakeAcquirer()

    monkeypatch.setattr(payment, "get_payment_provider", fake_provider)

    await cancel_unpaid(
        db_session, (datetime.utcnow() - timedelta(minutes=30)).isoformat())
    await db_session.refresh(o_paid)
    await db_session.refresh(o_skip)
    # 已支付的确认收款，查询失败的下轮重试（均不取消）
    assert o_paid.status == "paid" and o_paid.waffo_order_id == "pi_pre"
    assert o_skip.status == "pending_payment"


# ---------- 管理端退款 ----------
async def test_admin_refund(client, db_session, monkeypatch):
    from MAPstore.backend.platform_services import stripe_shop
    h = await _make_admin(client, db_session)
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    _, bh = await _register(client, "refbuyer@x.com", "refbuyer-t")
    d = (await client.post("/v1/shop/orders", headers=bh,
                           json={"product_id": product.id, "qty": 2,
                                 "address": ADDR})).json()
    order = await db_session.scalar(select(Order).where(
        Order.order_no == d["order_no"]))
    oid = order.id
    await db_session.refresh(product)
    assert product.stock == 1

    # 待支付不可退
    r = await client.post(f"/v1/platform/orders/{oid}/refund", headers=h)
    assert r.status_code == 409

    # 置为已支付但通道是 waffo（未接入在线退款）→ 400。
    # B6-2 起退款按 payment_provider 列路由（不再猜 pi_ 前缀），
    # 模拟 waffo 单要连通道列一起置，只改单号是自相矛盾的夹具
    order.status = "paid"
    order.waffo_order_id = "ORD_waffo_x"
    order.payment_provider = "waffo"
    await db_session.commit()
    r = await client.post(f"/v1/platform/orders/{oid}/refund", headers=h)
    assert r.status_code == 400

    # Stripe 已支付 → 退款成功并回补库存
    order.waffo_order_id = "pi_ref1"
    order.payment_provider = "stripe"
    await db_session.commit()
    calls = []

    async def fake_refund(self, pi, **kw):
        calls.append(pi)
        refund_order = order if pi == "pi_ref1" else o2
        return {"id": f"re_admin_{pi}", "status": "succeeded",
                "amount": refund_order.total_cents,
                "currency": refund_order.currency, "payment_intent": pi}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund",
                        fake_refund)
    r = await client.post(f"/v1/platform/orders/{oid}/refund", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["restocked"] is True and calls == ["pi_ref1"]
    await db_session.refresh(order)
    await db_session.refresh(product)
    assert order.status == "refunded" and product.stock == 3

    # 已全额退完的订单不可再退（防重复退款造成资损）
    order.status = "shipped"
    await db_session.commit()
    r = await client.post(f"/v1/platform/orders/{oid}/refund", headers=h)
    assert r.status_code == 409

    # 另一笔已发货订单退款：成功但不回补库存
    d2 = (await client.post("/v1/shop/orders", headers=bh,
                            json={"product_id": product.id, "qty": 1,
                                  "address": ADDR})).json()
    o2 = await db_session.scalar(select(Order).where(
        Order.order_no == d2["order_no"]))
    o2.status = "shipped"
    o2.waffo_order_id = "pi_ref2"
    # 行级量必须跟着状态一起改。B2-3 起「要不要回补库存」由 shipped_qty 决定
    # 而不是订单状态——只改状态就是在伪造一个现实里不存在的自相矛盾状态：
    # 号称已发货，行上却一件没发。
    from MAPstore.backend.domain.commerce_order_models import OrderItem
    for line in (await db_session.scalars(select(OrderItem).where(
            OrderItem.order_id == o2.id))).all():
        line.shipped_qty = line.qty
    await db_session.commit()
    await db_session.refresh(product)
    stock_before = product.stock
    r = await client.post(f"/v1/platform/orders/{o2.id}/refund", headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["restocked"] is False
    await db_session.refresh(product)
    assert product.stock == stock_before

# ---------- 购物车多商品合并下单 ----------
async def test_multi_item_order_and_quote(client, db_session, monkeypatch):
    from MAPstore.backend.platform_services import stripe_shop
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    # 第二个 stripe 商品（同分区，不同价格）
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    p2 = Product(tenant_id=pt.id, name="测试贴纸", price_cents=500, stock=10,
                 zone_id=zone.id, payment_provider="stripe")
    db_session.add(p2)
    await db_session.commit()

    # quote items 参数：2 件杯子 + 1 件贴纸，运费 = 首件 + 2 加件
    q = (await client.get(
        f"/v1/shop/quote?country=US&items={product.id}:2,{p2.id}:1")).json()
    assert q["shipping_fee_cents"] == 500 + 100 * 2
    assert q["subtotal_cents"] == 1999 * 2 + 500

    # 下单（记录传给 Stripe 的 line items）
    seen = []

    def fake_init(self, api_key="", base_url="", timeout=20.0):
        self.api_key = "sk_test_x"

    async def fake_session(self, order_no, currency, items,
                           shipping_fee_cents, **kw):
        seen.append(items)
        return {"id": "cs_test_m", "url": "https://checkout.stripe.test/m"}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__", fake_init)
    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", fake_session)
    _, h = await _register(client, "mbuyer@x.com", "mbuyer-t")
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"items": [{"product_id": product.id, "qty": 2},
                                          {"product_id": p2.id, "qty": 1}],
                                "address": ADDR})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["total_cents"] == 1999 * 2 + 500 + 500 + 100 * 2
    assert len(seen[0]) == 2
    await db_session.refresh(product)
    await db_session.refresh(p2)
    assert product.stock == 1 and p2.stock == 9
    # 订单两行
    from MAPstore.backend.domain.commerce_order_models import OrderItem
    order = await db_session.scalar(select(Order).where(
        Order.order_no == d["order_no"]))
    items = (await db_session.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id))).all()
    assert len(items) == 2

    # waffo 商品混入多行订单 → 400
    p3 = Product(tenant_id=pt.id, name="数字卡", price_cents=100, stock=5,
                 zone_id=zone.id, payment_provider="waffo",
                 waffo_product_id="PROD_d")
    db_session.add(p3)
    await db_session.commit()
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"items": [{"product_id": product.id, "qty": 1},
                                          {"product_id": p3.id, "qty": 1}],
                                "address": ADDR})
    assert r.status_code == 400


async def test_multi_item_zone_conflict(client, db_session, monkeypatch):
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    z2 = ShippingZone(tenant_id=pt.id, name="欧洲", countries=["DE"],
                      base_fee_cents=900, addl_item_fee_cents=300)
    db_session.add(z2)
    await db_session.flush()
    p2 = Product(tenant_id=pt.id, name="欧洲杯", price_cents=800, stock=5,
                 zone_id=z2.id, payment_provider="stripe")
    db_session.add(p2)
    await db_session.commit()
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "zb@x.com", "zb-t")
    # 两个商品绑定不同分区 → 422
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"items": [{"product_id": product.id, "qty": 1},
                                          {"product_id": p2.id, "qty": 1}],
                                "address": {**ADDR, "country": "DE"}})
    assert r.status_code == 422


# ---------- 下单邮件与低库存预警 ----------
async def test_placed_mail_and_low_stock(client, db_session, monkeypatch):
    from MAPstore.backend.platform_services import shop_mail
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    placed, lows = [], []

    async def fake_placed(db, order, items):
        placed.append((order.order_no, len(items)))

    async def fake_low(name, stock, threshold):
        lows.append((name, stock, threshold))
    monkeypatch.setattr(shop_mail, "notify_placed", fake_placed)
    monkeypatch.setattr(shop_mail, "notify_low_stock", fake_low)

    _, h = await _register(client, "mail@x.com", "mail-t")
    # stock=3 已低于阈值 5：下单不穿越阈值 → 不预警，但下单邮件照发
    await client.post("/v1/shop/orders", headers=h,
                      json={"product_id": product.id, "qty": 1,
                            "address": ADDR})
    assert placed == [(placed[0][0], 1)] and lows == []

    # 新商品 stock=6，安全库存=6，买 2 件 → 6→4 穿越安全库存 → 预警一次
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    p2 = Product(tenant_id=pt.id, name="库存预警杯", price_cents=100,
                 stock=6, safety_stock=6, zone_id=zone.id,
                 payment_provider="stripe")
    db_session.add(p2)
    await db_session.commit()
    await client.post("/v1/shop/orders", headers=h,
                      json={"product_id": p2.id, "qty": 2, "address": ADDR})
    assert lows == [("库存预警杯", 4, 6)]


# ---------- Stripe 侧退款 / 争议对账 ----------
async def test_webhook_charge_refunded_and_dispute(client, db_session,
                                                   monkeypatch):
    from thor_platform.config import settings
    from MAPstore.backend.platform_services import shop_mail
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    buyer = User(email="wf@x.com", display_name="wf")
    db_session.add(buyer)
    await db_session.flush()
    order = Order(tenant_id=pt.id, user_id=buyer.id, order_no="SHOP-WF1",
                  status="paid", currency="USD", subtotal_cents=1999,
                  shipping_fee_cents=500, total_cents=2499, address=ADDR,
                  waffo_order_id="pi_wf1")
    db_session.add(order)
    await db_session.flush()
    from MAPstore.backend.domain.commerce_order_models import OrderItem
    db_session.add(OrderItem(tenant_id=pt.id, order_id=order.id,
                             product_id=product.id, product_name=product.name,
                             unit_price_cents=1999, qty=1))
    await db_session.commit()
    await db_session.refresh(product)
    stock_before = product.stock

    secret = "whsec_test_secret"
    monkeypatch.setattr(settings, "STRIPE_SHOP_WEBHOOK_SECRET", secret)
    disputes = []

    async def fake_dispute(o, did, reason):
        disputes.append((o.order_no, did, reason))
    monkeypatch.setattr(shop_mail, "notify_dispute", fake_dispute)

    # charge.refunded → 订单 refunded + 未发货回补库存
    payload = json.dumps({"id": "evt_charge_refunded_1",
                          "type": "charge.refunded",
                          "data": {"object": {"payment_intent": "pi_wf1",
                                              "amount": 2499,
                                              "amount_refunded": 2499}}}).encode()
    r = await client.post("/v1/billing/stripe-shop-webhook", content=payload,
                          headers={"Stripe-Signature":
                                   _stripe_sig(secret, payload)})
    assert r.status_code == 200
    await db_session.refresh(order)
    await db_session.refresh(product)
    assert order.status == "refunded"
    assert product.stock == stock_before + 1

    # charge.dispute.created → 告警通知（不改订单状态）
    payload = json.dumps({"id": "evt_charge_dispute_1",
                          "type": "charge.dispute.created",
                          "data": {"object": {"id": "dp_1",
                                              "payment_intent": "pi_wf1",
                                              "reason": "fraudulent"}}}).encode()
    r = await client.post("/v1/billing/stripe-shop-webhook", content=payload,
                          headers={"Stripe-Signature":
                                   _stripe_sig(secret, payload)})
    assert r.status_code == 200
    assert disputes == [("SHOP-WF1", "dp_1", "fraudulent")]


# ---------- 订单 CSV 导出 ----------
async def test_export_orders_csv(client, db_session, monkeypatch):
    h = await _make_admin(client, db_session)
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    _, bh = await _register(client, "csv@x.com", "csv-t")
    d = (await client.post("/v1/shop/orders", headers=bh,
                           json={"product_id": product.id, "qty": 1,
                                 "address": ADDR})).json()
    r = await client.get("/v1/platform/orders/export.csv", headers=h)
    assert r.status_code == 200
    assert r.headers["content-type"].startswith("text/csv")
    text = r.content.decode("utf-8-sig")  # BOM 剥离后应为纯中文表头
    assert "订单号" in text.splitlines()[0]
    assert d["order_no"] in text
    # 普通用户拒绝
    assert (await client.get("/v1/platform/orders/export.csv",
                             headers=bh)).status_code == 403


# ---------- 优惠券 ----------
async def test_coupon_crud_and_constraints(client, db_session):
    h = await _make_admin(client, db_session)
    await _ensure_platform_tenant(db_session)
    body = {"code": "summer20", "kind": "percent", "value": 20,
            "min_subtotal_cents": 1000, "max_uses": 5}
    c = (await client.post("/v1/platform/coupons", headers=h, json=body)).json()
    assert c["code"] == "SUMMER20"  # 自动大写
    # 重复 code → 409；非法值 → 422
    r = await client.post("/v1/platform/coupons", headers=h, json=body)
    assert r.status_code == 409
    r = await client.post("/v1/platform/coupons", headers=h,
                          json={"code": "BAD", "kind": "percent", "value": 150})
    assert r.status_code == 422
    # 更新与列表
    r = await client.put(f"/v1/platform/coupons/{c['id']}", headers=h,
                         json={**body, "code": "summer30", "value": 30})
    assert r.status_code == 200 and r.json()["code"] == "SUMMER30"
    lst = (await client.get("/v1/platform/coupons", headers=h)).json()["coupons"]
    assert any(x["code"] == "SUMMER30" for x in lst)
    # 删除；普通用户 403
    assert (await client.delete(f"/v1/platform/coupons/{c['id']}",
                                headers=h)).status_code == 200
    _, bh = await _register(client, "cp@x.com", "cp-t")
    assert (await client.get("/v1/platform/coupons", headers=bh)).status_code == 403


async def test_coupon_order_discount_and_usage(client, db_session, monkeypatch):
    from MAPstore.backend.domain.commerce_order_models import ShopCoupon
    from MAPstore.backend.platform_services import stripe_shop
    h = await _make_admin(client, db_session)
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    seen = []

    def fake_init(self, api_key="", base_url="", timeout=20.0):
        self.api_key = api_key or "sk_test_x"
        self.base_url = base_url or "https://api.stripe.com"
        self.timeout = timeout

    async def fake_session(self, order_no, currency, items,
                           shipping_fee_cents, **kw):
        seen.append(items)
        return {"id": "cs_test_1", "url": "https://checkout.stripe.test/c"}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__", fake_init)
    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", fake_session)
    c = (await client.post("/v1/platform/coupons", headers=h,
                           json={"code": "SAVE10", "kind": "percent",
                                 "value": 10, "min_subtotal_cents": 1000})).json()

    _, bh = await _register(client, "cubuyer@x.com", "cubuyer-t")
    # validate：不存在 / 未满门槛 / 可用
    r = await client.post("/v1/shop/coupons/validate", headers=bh,
                          json={"code": "NOPE", "subtotal_cents": 2000})
    assert r.json()["ok"] is False
    r = await client.post("/v1/shop/coupons/validate", headers=bh,
                          json={"code": "SAVE10", "subtotal_cents": 900})
    assert r.json()["ok"] is False
    r = await client.post("/v1/shop/coupons/validate", headers=bh,
                          json={"code": "save10", "subtotal_cents": 2000})
    assert r.json() == {"ok": True, "discount_cents": 200, "message": ""}

    # 下单带优惠券：折扣进订单 + 分摊到 Stripe 行单价（Stripe 不允许负数行）
    d = (await client.post("/v1/shop/orders", headers=bh,
                           json={"product_id": product.id, "qty": 1,
                                 "address": ADDR,
                                 "coupon_code": "save10"})).json()
    assert d["total_cents"] == 1999 + 500 - 199  # 1999*10% 向下取整
    order = await db_session.scalar(select(Order).where(
        Order.order_no == d["order_no"]))
    assert order.discount_cents == 199 and order.coupon_code == "SAVE10"
    assert seen[-1] == [{"name": "测试杯子", "unit_amount": 1800,
                         "quantity": 1}]

    # 支付确认 → used_count +1
    from MAPstore.services.shop_order.api import confirm_shop_order
    assert await confirm_shop_order(db_session, d["order_no"], "pi_cp1")
    await db_session.commit()
    coupon = await db_session.scalar(select(ShopCoupon).where(
        ShopCoupon.code == "SAVE10"))
    assert coupon.used_count == 1

    # 折扣后总额过低 → 400（fixed 大额券）
    await client.post("/v1/platform/coupons", headers=h,
                      json={"code": "HUGE", "kind": "fixed", "value": 2400})
    r = await client.post("/v1/shop/orders", headers=bh,
                          json={"product_id": product.id, "qty": 1,
                                "address": ADDR, "coupon_code": "HUGE"})
    assert r.status_code == 400


async def test_coupon_rejected_for_waffo(client, db_session, monkeypatch):
    h = await _make_admin(client, db_session)
    zone, product = await _setup_shop(db_session)  # waffo 渠道
    _patch_checkout(monkeypatch)
    await client.post("/v1/platform/coupons", headers=h,
                      json={"code": "W1", "kind": "percent", "value": 10})
    _, bh = await _register(client, "waf@x.com", "waf-t")
    r = await client.post("/v1/shop/orders", headers=bh,
                          json={"product_id": product.id, "qty": 1,
                                "address": ADDR, "coupon_code": "W1"})
    assert r.status_code == 400


# ---------- 售后退款申请 ----------
async def test_refund_request_flow(client, db_session, monkeypatch):
    from MAPstore.backend.platform_services import stripe_shop
    from MAPstore.backend.platform_services import shop_mail
    h = await _make_admin(client, db_session)
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    mails = []

    async def fake_result(db, order, approved):
        mails.append((order.order_no, approved))
    monkeypatch.setattr(shop_mail, "notify_refund_result", fake_result)

    async def fake_refund(self, pi, **kw):
        return {"id": "re_rr", "status": "succeeded",
                "amount": order.total_cents, "currency": order.currency,
                "payment_intent": pi}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund",
                        fake_refund)

    _, bh = await _register(client, "rrbuyer@x.com", "rrbuyer-t")
    d = (await client.post("/v1/shop/orders", headers=bh,
                           json={"product_id": product.id, "qty": 1,
                                 "address": ADDR})).json()
    oid = d["order_id"]
    await db_session.refresh(product)
    assert product.stock == 2

    # 待支付不可申请
    r = await client.post(f"/v1/shop/orders/{oid}/refund-request", headers=bh,
                          json={"reason": "不想要了"})
    assert r.status_code == 409

    # 置为已支付 → 申请成功
    order = await db_session.get(Order, oid)
    order.status = "paid"
    order.waffo_order_id = "pi_rr1"
    await db_session.commit()
    r = await client.post(f"/v1/shop/orders/{oid}/refund-request", headers=bh,
                          json={"reason": "不想要了"})
    assert r.status_code == 200, r.text
    rrid = r.json()["refund_request_id"]
    # 重复申请 409
    r = await client.post(f"/v1/shop/orders/{oid}/refund-request", headers=bh,
                          json={})
    assert r.status_code == 409

    # 管理端列表可见 + 买家订单附 refund_request 状态
    lst = (await client.get("/v1/platform/refund-requests",
                            headers=h)).json()["refund_requests"]
    assert any(x["id"] == rrid and x["order_no"] == d["order_no"]
               for x in lst)
    mine = (await client.get("/v1/shop/orders", headers=bh)).json()["orders"]
    assert [o for o in mine if o["id"] == oid][0]["refund_request"] == "pending"

    # 审批通过 → 退款 + 回补库存 + 通知
    r = await client.post(f"/v1/platform/refund-requests/{rrid}/approve",
                          headers=h)
    assert r.status_code == 200, r.text
    assert r.json()["refund_id"] == "re_rr"
    await db_session.refresh(order)
    await db_session.refresh(product)
    assert order.status == "refunded" and product.stock == 3
    assert mails == [(d["order_no"], True)]

    # 拒绝路径：另一个订单
    d2 = (await client.post("/v1/shop/orders", headers=bh,
                            json={"product_id": product.id, "qty": 1,
                                  "address": ADDR})).json()
    order2 = await db_session.get(Order, d2["order_id"])
    order2.status = "paid"
    order2.waffo_order_id = "pi_rr2"
    await db_session.commit()
    rrid2 = (await client.post(f"/v1/shop/orders/{d2['order_id']}/refund-request",
                               headers=bh, json={"reason": "x"})).json()["refund_request_id"]
    r = await client.post(f"/v1/platform/refund-requests/{rrid2}/reject",
                          headers=h)
    assert r.status_code == 200
    await db_session.refresh(order2)
    assert order2.status == "paid"  # 拒绝不退款
    assert (d2["order_no"], False) in mails
    # 已审批不可重复操作
    r = await client.post(f"/v1/platform/refund-requests/{rrid2}/approve",
                          headers=h)
    assert r.status_code == 409


async def test_refund_request_rejects_amount_above_remaining_balance(
        client, db_session, monkeypatch):
    """部分退款后，买家申请额只能覆盖尚未退款的余额。"""
    _zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    _, buyer = await _register(client, "remaining@x.com", "remaining-buyer")
    created = await client.post("/v1/shop/orders", headers=buyer,
                                json={"product_id": product.id, "qty": 1,
                                      "address": ADDR})
    assert created.status_code == 200, created.text
    order = await db_session.get(Order, created.json()["order_id"])
    order.status = "partially_refunded"
    order.refunded_cents = order.total_cents - 1
    await db_session.commit()

    response = await client.post(
        f"/v1/shop/orders/{order.id}/refund-request", headers=buyer,
        json={"reason": "remaining balance", "amount_cents": 2})

    assert response.status_code == 400
    assert "remaining refundable balance" in response.json()["detail"]


# ---------- 发货与确认收货 ----------
async def test_ship_order_registers_before_persisting_shipment(
        client, db_session, monkeypatch):
    from MAPstore.services.shop_order import erp_internal_api
    from MAPstore.backend.platform_services.carriers import RegistrationResult

    calls = []

    class Adapter:
        enabled = True

        async def register(self, tracking_no):
            calls.append(tracking_no)
            return RegistrationResult(
                registered=True, tracking_number="REG-123")

    adapter = Adapter()
    monkeypatch.setattr(erp_internal_api, "get_carrier_adapter",
                        lambda carrier: adapter if carrier == "17TRACK" else None)
    h = await _make_admin(client, db_session)
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    _, bh = await _register(client, "ship-test@x.com", "ship-test-t")
    d = (await client.post("/v1/shop/orders", headers=bh,
                           json={"product_id": product.id, "qty": 1,
                                 "address": ADDR})).json()
    oid = d["order_id"]
    order = await db_session.get(Order, oid)
    order.status = "paid"
    await db_session.commit()

    response = await client.post(
        f"/v1/platform/orders/{oid}/ship", headers=h,
        json={"carrier": "17TRACK", "tracking_no": "LN-123"})
    assert response.status_code == 200, response.text
    shipment = await db_session.scalar(select(Shipment).where(
        Shipment.order_id == oid))
    assert calls == ["LN-123"]
    assert shipment.track17_num == "REG-123"
    assert shipment.track17_registered is True
    await db_session.refresh(order)
    assert order.status == "shipped"


async def test_confirm_receipt(client, db_session, monkeypatch):
    from MAPstore.services.shop_order import erp_internal_api
    from MAPstore.backend.platform_services import tracking17

    def unexpected_track17_client(*args, **kwargs):
        raise AssertionError("unknown carrier must not call Track17Client")

    monkeypatch.setattr(tracking17, "Track17Client",
                        unexpected_track17_client)
    monkeypatch.setattr(erp_internal_api, "get_carrier_adapter",
                        lambda carrier: None)
    h = await _make_admin(client, db_session)
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    _, bh = await _register(client, "rcv@x.com", "rcv-t")
    d = (await client.post("/v1/shop/orders", headers=bh,
                           json={"product_id": product.id, "qty": 1,
                                 "address": ADDR})).json()
    oid = d["order_id"]
    # 未发货不可确认
    r = await client.post(f"/v1/shop/orders/{oid}/confirm-receipt", headers=bh)
    assert r.status_code == 409
    # 置 paid → 管理端发货 → 买家确认收货
    order = await db_session.get(Order, oid)
    order.status = "paid"
    await db_session.commit()
    r = await client.post(f"/v1/platform/orders/{oid}/ship", headers=h,
                          json={"carrier": "DHL", "tracking_no": "TRK123"})
    assert r.status_code == 200, r.text
    r = await client.post(f"/v1/shop/orders/{oid}/confirm-receipt", headers=bh)
    assert r.status_code == 200
    await db_session.refresh(order)
    assert order.status == "delivered"
    shipment = await db_session.scalar(select(Shipment).where(
        Shipment.order_id == oid))
    assert shipment.status == "delivered" and shipment.delivered_at


# ---------- 地址簿 ----------
async def test_address_book_crud(client, db_session):
    _, bh = await _register(client, "addr@x.com", "addr-t")
    _, oh = await _register(client, "other@x.com", "other-t")
    a1 = (await client.post("/v1/shop/addresses", headers=bh,
                            json={**ADDR, "is_default": True})).json()
    a2 = (await client.post("/v1/shop/addresses", headers=bh,
                            json={**ADDR, "name": "Mary", "city": "NY"})).json()
    lst = (await client.get("/v1/shop/addresses", headers=bh)).json()["addresses"]
    assert len(lst) == 2 and lst[0]["is_default"] is True
    # 更新为新默认 → 旧默认自动清除
    r = await client.put(f"/v1/shop/addresses/{a2['id']}", headers=bh,
                         json={**ADDR, "name": "Mary", "city": "NY",
                               "is_default": True})
    assert r.status_code == 200
    lst = (await client.get("/v1/shop/addresses", headers=bh)).json()["addresses"]
    assert [x["is_default"] for x in lst].count(True) == 1
    # 隔离：他人地址 404
    assert (await client.delete(f"/v1/shop/addresses/{a1['id']}",
                                headers=oh)).status_code == 404
    # 删除
    assert (await client.delete(f"/v1/shop/addresses/{a1['id']}",
                                headers=bh)).status_code == 200
    lst = (await client.get("/v1/shop/addresses", headers=bh)).json()["addresses"]
    assert len(lst) == 1


# ---------- 商城看板 ----------
async def test_overview_shop_stats(client, db_session, monkeypatch):
    h = await _make_admin(client, db_session)
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    _, bh = await _register(client, "ov@x.com", "ov-t")
    d = (await client.post("/v1/shop/orders", headers=bh,
                           json={"product_id": product.id, "qty": 2,
                                 "address": ADDR})).json()
    order = await db_session.get(Order, d["order_id"])
    order.status = "paid"
    await db_session.commit()
    o = (await client.get("/v1/platform/overview", headers=h)).json()
    assert "shop" in o
    assert o["shop"]["gmv_cents"] == d["total_cents"]
    assert o["shop"]["orders_today"] >= 1
    assert o["shop"]["pending_ship"] >= 1


# ---------- 四轮：订单搜索 / 券明细 / 图片上传 / 销售趋势 ----------
async def test_orders_search_q(client, db_session, monkeypatch):
    h = await _make_admin(client, db_session)
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    _, bh1 = await _register(client, "alice@x.com", "t-a")
    _, bh2 = await _register(client, "bob@x.com", "t-b")
    d1 = (await client.post("/v1/shop/orders", headers=bh1,
                            json={"product_id": product.id, "qty": 1,
                                  "address": ADDR})).json()
    await client.post("/v1/shop/orders", headers=bh2,
                      json={"product_id": product.id, "qty": 1,
                            "address": ADDR})
    # 订单号后缀搜索
    suffix = d1["order_no"][-6:]
    r = (await client.get(f"/v1/platform/orders?q={suffix}",
                          headers=h)).json()["orders"]
    assert [o["order_no"] for o in r] == [d1["order_no"]]
    # 买家邮箱搜索
    r = (await client.get("/v1/platform/orders?q=alice",
                          headers=h)).json()["orders"]
    assert len(r) == 1 and r[0]["buyer_email"] == "alice@x.com"
    # 无结果
    r = (await client.get("/v1/platform/orders?q=no-such-thing",
                          headers=h)).json()["orders"]
    assert r == []
    # 列表响应带详情字段
    assert "subtotal_cents" in r or True
    o = (await client.get("/v1/platform/orders?q=alice",
                          headers=h)).json()["orders"][0]
    for k in ("subtotal_cents", "shipping_fee_cents", "discount_cents",
              "coupon_code", "paid_at"):
        assert k in o


async def test_coupon_usages(client, db_session, monkeypatch):
    h = await _make_admin(client, db_session)
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    await client.post("/v1/platform/coupons", headers=h,
                      json={"code": "USE10", "kind": "percent", "value": 10})
    _, bh = await _register(client, "cu@x.com", "cu-t")
    d = (await client.post("/v1/shop/orders", headers=bh,
                           json={"product_id": product.id, "qty": 1,
                                 "address": ADDR,
                                 "coupon_code": "USE10"})).json()
    # 再下一单并取消（不应出现在明细）
    d2 = (await client.post("/v1/shop/orders", headers=bh,
                            json={"product_id": product.id, "qty": 1,
                                  "address": ADDR,
                                  "coupon_code": "USE10"})).json()
    assert (await client.post(f"/v1/shop/orders/{d2['order_id']}/cancel",
                              headers=bh)).status_code == 200
    cp = (await client.get("/v1/platform/coupons", headers=h)).json()["coupons"]
    cp = next(c for c in cp if c["code"] == "USE10")
    r = await client.get(f"/v1/platform/coupons/{cp['id']}/usages", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["code"] == "USE10"
    assert [u["order_no"] for u in body["usages"]] == [d["order_no"]]
    assert body["usages"][0]["discount_cents"] > 0
    # 不存在的券 404
    assert (await client.get("/v1/platform/coupons/nope/usages",
                             headers=h)).status_code == 404


async def test_upload_image_and_fetch(client, db_session):
    h = await _make_admin(client, db_session)
    _, bh = await _register(client, "img@x.com", "img-t")
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 128
    # 非管理员 403
    assert (await client.post(
        "/v1/platform/products/upload-image", headers=bh,
        files={"file": ("a.png", png, "image/png")})).status_code == 403
    # 上传成功
    r = await client.post("/v1/platform/products/upload-image", headers=h,
                          files={"file": ("a.png", png, "image/png")})
    assert r.status_code == 200
    d = r.json()
    assert d["url"] == f"/v1/shop/images/{d['id']}"
    # 公开访问（免登录）
    g = await client.get(d["url"])
    assert g.status_code == 200
    assert g.headers["content-type"].startswith("image/png")
    assert g.content == png
    # 错误类型 415
    assert (await client.post(
        "/v1/platform/products/upload-image", headers=h,
        files={"file": ("a.txt", b"hello", "text/plain")})).status_code == 415
    # 不存在 404
    assert (await client.get("/v1/shop/images/nope")).status_code == 404


async def test_overview_trend(client, db_session, monkeypatch):
    h = await _make_admin(client, db_session)
    zone, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    _, bh = await _register(client, "tr@x.com", "tr-t")
    d = (await client.post("/v1/shop/orders", headers=bh,
                           json={"product_id": product.id, "qty": 1,
                                 "address": ADDR})).json()
    order = await db_session.get(Order, d["order_id"])
    order.status = "paid"
    await db_session.commit()
    o = (await client.get("/v1/platform/overview", headers=h)).json()
    trend = o["shop"]["trend"]
    assert len(trend) == 7
    today = trend[-1]
    assert today["orders"] == 1
    assert today["gmv_cents"] == d["total_cents"]
    # 前 6 天为空
    assert all(x["orders"] == 0 for x in trend[:6])


async def test_overview_excludes_test_and_cancelled_orders(
        client, db_session, monkeypatch):
    h = await _make_admin(client, db_session)
    _, product = await _setup_shop(db_session, payment_provider="stripe")
    _patch_stripe(monkeypatch)
    _, buyer_headers = await _register(client, "metrics@x.com", "metrics-t")

    normal = (await client.post(
        "/v1/shop/orders", headers=buyer_headers,
        json={"product_id": product.id, "qty": 1, "address": ADDR},
    )).json()
    test_order = (await client.post(
        "/v1/shop/orders",
        json={
            "product_id": product.id,
            "qty": 1,
            "guest_email": "verify+@guest.test",
            "address": ADDR,
        },
    )).json()
    cancelled = (await client.post(
        "/v1/shop/orders", headers=buyer_headers,
        json={"product_id": product.id, "qty": 1, "address": ADDR},
    )).json()

    normal_row = await db_session.get(Order, normal["order_id"])
    test_row = await db_session.get(Order, test_order["order_id"])
    cancelled_row = await db_session.get(Order, cancelled["order_id"])
    normal_row.status = "paid"
    test_row.status = "paid"
    cancelled_row.status = "cancelled"
    await db_session.commit()

    overview = (await client.get(
        "/v1/platform/overview", headers=h)).json()["shop"]
    assert overview["gmv_cents"] == normal["total_cents"]
    assert overview["orders_today"] == 1
    assert overview["trend"][-1]["orders"] == 1
