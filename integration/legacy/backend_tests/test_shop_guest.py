"""访客下单：免登录结算、令牌查单、认领归户、越权防护。"""
import pytest
from sqlalchemy import select

from thor.domain.models import Tenant, User, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, ShippingZone
from MAPstore.backend.domain.order_models import CheckoutSaga

pytestmark = pytest.mark.asyncio

ADDR = {"name": "John", "phone": "1", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}


async def _register(client, email, tenant):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email="guestboss@x.com"):
    cred, _ = await _register(client, email, "guest-boss")
    u = await db_session.scalar(select(User).where(User.email == cred["email"]))
    u.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _setup(db_session):
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
    zone = ShippingZone(tenant_id=pt.id, name="NA", countries=["US"],
                        base_fee_cents=500)
    db_session.add(zone)
    await db_session.flush()
    product = Product(tenant_id=pt.id, name="Mug", price_cents=1500, stock=10,
                      zone_id=zone.id, payment_provider="stripe")
    db_session.add(product)
    await db_session.commit()
    return pt, product


def _patch_stripe(monkeypatch, sink=None):
    from MAPstore.backend.platform_services import stripe_shop

    def fake_init(self, api_key="", base_url="", timeout=20.0):
        self.api_key, self.base_url, self.timeout = "sk", "https://x", timeout

    async def fake(self, order_no, currency, items, shipping_fee_cents, **kw):
        if sink is not None:
            sink.append(kw.get("customer_email"))
        return {"id": "cs_1", "url": "https://checkout.test/c"}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__", fake_init)
    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", fake)


async def _guest_order(client, product, monkeypatch, email="buyer@guest.com",
                       sink=None, idempotency_key=None):
    _patch_stripe(monkeypatch, sink)
    headers = ({"Idempotency-Key": idempotency_key}
               if idempotency_key else None)
    r = await client.post("/v1/shop/orders",
                          headers=headers,
                          json={"product_id": product.id, "qty": 1,
                                "address": ADDR, "guest_email": email})
    assert r.status_code == 200, r.text
    return r.json()


# ---------- 免登录下单 ----------
async def test_guest_can_place_order_without_account(client, db_session,
                                                     monkeypatch):
    _, product = await _setup(db_session)
    sink = []
    d = await _guest_order(client, product, monkeypatch, sink=sink)
    assert d["guest_token"], "访客下单必须返回查询令牌"
    assert d["checkout_url"]

    order = await db_session.get(Order, d["order_id"])
    assert order.user_id == "" and order.guest_email == "buyer@guest.com"
    # 库里只存哈希，不存明文令牌
    assert order.guest_token_hash and order.guest_token_hash != d["guest_token"]
    assert len(order.guest_token_hash) == 64
    # 收银台仍能收到买家邮箱以便发收据
    assert sink == ["buyer@guest.com"]
    await db_session.refresh(product)
    assert product.stock == 9


async def test_guest_checkout_requires_valid_email(client, db_session,
                                                   monkeypatch):
    _, product = await _setup(db_session)
    _patch_stripe(monkeypatch)
    for bad in (None, "", "notanemail", "a@"):
        r = await client.post("/v1/shop/orders",
                              json={"product_id": product.id, "qty": 1,
                                    "address": ADDR, "guest_email": bad})
        assert r.status_code == 400, f"{bad} 应被拒绝"


async def test_checkout_without_real_acquirer_leaves_no_saga_or_stock_hold(
        client, db_session, monkeypatch):
    """A delivery zone is insufficient: payment routing must pass before stock.

    This nails the release invariant for countries that have a configured
    delivery zone but no online payment route.  The request must fail before
    the saga is persisted or the Catalog stock projection is adjusted.
    """
    _, product = await _setup(db_session)
    from MAPstore.backend.platform_services import payment

    class UnavailableAcquirer:
        provider = "stub"

        def available(self):
            return False

    async def no_acquirer(db, name="", **kwargs):
        assert name == ""
        assert kwargs == {"country": "US", "currency": "USD"}
        return UnavailableAcquirer()

    monkeypatch.setattr(payment, "get_payment_provider", no_acquirer)
    key = "payment-route-preflight"
    response = await client.post(
        "/v1/shop/orders", headers={"Idempotency-Key": key}, json={
            "product_id": product.id, "qty": 1, "address": ADDR,
            "guest_email": "no-route@guest.com",
        })
    assert response.status_code == 502, response.text
    assert "no payment channel" in response.json()["detail"]
    await db_session.refresh(product)
    assert product.stock == 10
    assert await db_session.scalar(select(CheckoutSaga).where(
        CheckoutSaga.checkout_key == key)) is None
    assert await db_session.scalar(select(Order).where(
        Order.checkout_idempotency_key == key)) is None


async def test_checkout_without_supported_method_leaves_no_saga_or_stock_hold(
        client, db_session, monkeypatch):
    """An online provider with no destination method is not checkout-ready."""
    _, product = await _setup(db_session)
    from MAPstore.backend.platform_services import payment

    class MethodlessAcquirer:
        provider = "stripe"

        def available(self):
            return True

        def supported_methods(self, country):
            assert country == "US"
            return []

    async def no_supported_method(db, name="", **kwargs):
        assert name == ""
        assert kwargs == {"country": "US", "currency": "USD"}
        return MethodlessAcquirer()

    monkeypatch.setattr(payment, "get_payment_provider", no_supported_method)
    key = "payment-method-preflight"
    response = await client.post(
        "/v1/shop/orders", headers={"Idempotency-Key": key}, json={
            "product_id": product.id, "qty": 1, "address": ADDR,
            "guest_email": "no-method@guest.com",
        })
    assert response.status_code == 502, response.text
    assert "no payment channel" in response.json()["detail"]
    await db_session.refresh(product)
    assert product.stock == 10
    assert await db_session.scalar(select(CheckoutSaga).where(
        CheckoutSaga.checkout_key == key)) is None
    assert await db_session.scalar(select(Order).where(
        Order.checkout_idempotency_key == key)) is None


async def test_waffo_preflight_failure_leaves_no_saga_or_stock_hold(
        client, db_session, monkeypatch):
    """A missing/unreadable Waffo SKU must fail before the stock boundary."""
    _, product = await _setup(db_session)
    product.payment_provider = "waffo"
    product.waffo_product_id = "PROD_missing"
    await db_session.commit()
    from thor.platform.infra import waffo

    class MissingWaffo:
        def __init__(self, *args, **kwargs):
            raise waffo.WaffoError(0, [{"message": "not configured"}])

    monkeypatch.setattr(waffo, "PancakeClient", MissingWaffo)
    key = "waffo-route-preflight"
    response = await client.post(
        "/v1/shop/orders", headers={"Idempotency-Key": key}, json={
            "product_id": product.id, "qty": 1, "address": ADDR,
            "guest_email": "no-waffo@guest.com",
        })
    assert response.status_code == 502, response.text
    assert "no payment channel" in response.json()["detail"]
    await db_session.refresh(product)
    assert product.stock == 10
    assert await db_session.scalar(select(CheckoutSaga).where(
        CheckoutSaga.checkout_key == key)) is None
    assert await db_session.scalar(select(Order).where(
        Order.checkout_idempotency_key == key)) is None


async def test_payment_methods_follow_waffo_cart_not_stripe(
        client, db_session, monkeypatch):
    """The buyer never sees a Stripe card for a concrete Waffo cart."""
    _, product = await _setup(db_session)
    product.payment_provider = "waffo"
    product.waffo_product_id = "PROD_ready"
    await db_session.commit()
    from thor.platform.infra import waffo

    class ReadyWaffo:
        def __init__(self, *args, **kwargs):
            pass

        async def get_onetime_product(self, product_id):
            assert product_id == "PROD_ready"
            return {"id": product_id, "status": "active"}

    monkeypatch.setattr(waffo, "PancakeClient", ReadyWaffo)
    response = await client.get("/v1/shop/payment-methods", params={
        "country": "US", "currency": "USD", "items": f"{product.id}:1"})
    assert response.status_code == 200, response.text
    assert response.json()["methods"] == [{
        "code": "waffo", "display_name": "Secure checkout", "kind": "online",
        "countries": ["US"], "currencies": ["USD"], "cod": False,
        "provider": "waffo",
    }]


async def test_guest_checkout_idempotency_replays_original_order(
        client, db_session, monkeypatch):
    _, product = await _setup(db_session)
    key = "guest-checkout-retry-1"
    sink = []
    first = await _guest_order(client, product, monkeypatch, sink=sink,
                               idempotency_key=key)
    second = await _guest_order(client, product, monkeypatch, sink=sink,
                                idempotency_key=key)

    assert second["order_id"] == first["order_id"]
    assert second["order_no"] == first["order_no"]
    assert second["checkout_url"] == first["checkout_url"]
    assert second["guest_token"] is None  # never persist credential plaintext
    assert sink == ["buyer@guest.com"], "retry must not create another payment session"
    await db_session.refresh(product)
    assert product.stock == 9, "retry must not reserve stock twice"


async def test_checkout_idempotency_key_rejects_different_payload(
        client, db_session, monkeypatch):
    _, product = await _setup(db_session)
    key = "guest-checkout-conflict-1"
    await _guest_order(client, product, monkeypatch, idempotency_key=key)
    r = await client.post("/v1/shop/orders", headers={"Idempotency-Key": key},
                          json={"product_id": product.id, "qty": 2,
                                "address": ADDR, "guest_email": "buyer@guest.com"})
    assert r.status_code == 409
    assert "idempotency" in r.json()["detail"]


async def test_waffo_checkout_uses_stable_attempt_external_reference(
        client, db_session, monkeypatch):
    """Waffo has no HTTP header primitive; its merchant external ID is stable."""
    _, product = await _setup(db_session)
    product.payment_provider = "waffo"
    product.waffo_product_id = "PROD_attempt"
    await db_session.commit()
    from thor.platform.infra import waffo

    captured = {}
    monkeypatch.setattr(waffo.PancakeClient, "__init__", lambda self: None)

    async def get_onetime_product(self, product_id):
        assert product_id == "PROD_attempt"
        return {"id": product_id, "status": "active"}

    async def create(self, product_id, currency, **kwargs):
        captured["product_id"] = product_id
        captured.update(kwargs)
        return {"sessionId": "waffo_attempt", "checkoutUrl": "https://waffo.test/c"}

    monkeypatch.setattr(waffo.PancakeClient, "get_onetime_product",
                        get_onetime_product)
    monkeypatch.setattr(waffo.PancakeClient, "create_checkout_session", create)
    key = "waffo-checkout-attempt-1"
    r = await client.post("/v1/shop/orders", headers={"Idempotency-Key": key},
                          json={"product_id": product.id, "qty": 1,
                                "address": ADDR, "guest_email": "waffo@guest.com"})

    assert r.status_code == 200, r.text
    assert captured["product_id"] == "PROD_attempt"
    assert captured["external_order_id"] == f"shop:{key}"
    assert captured["metadata"]["order_no"] == r.json()["order_no"]


async def test_logged_in_order_has_no_guest_token(client, db_session,
                                                  monkeypatch):
    _, product = await _setup(db_session)
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "member@x.com", "member-t")
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "qty": 1,
                                "address": ADDR,
                                "guest_email": "ignored@x.com"})
    assert r.status_code == 200
    assert r.json()["guest_token"] is None
    order = await db_session.get(Order, r.json()["order_id"])
    assert order.user_id and order.guest_email == ""
    saga = await db_session.scalar(select(CheckoutSaga).where(
        CheckoutSaga.order_id == order.id))
    assert saga and saga.checkout_payload["customer_email"] == "member@x.com"


async def test_invalid_bearer_token_is_rejected_not_treated_as_guest(
        client, db_session, monkeypatch):
    """过期/伪造 token 必须拒绝，不能悄悄降级成访客下单。"""
    _, product = await _setup(db_session)
    _patch_stripe(monkeypatch)
    r = await client.post(
        "/v1/shop/orders", headers={"Authorization": "Bearer garbage"},
        json={"product_id": product.id, "qty": 1, "address": ADDR,
              "guest_email": "x@guest.com"})
    assert r.status_code == 401


# ---------- 令牌查单 ----------
async def test_guest_lookup_returns_order_detail(client, db_session,
                                                 monkeypatch):
    _, product = await _setup(db_session)
    d = await _guest_order(client, product, monkeypatch)
    r = await client.post("/v1/shop/guest/orders/lookup",
                          json={"order_no": d["order_no"],
                                "token": d["guest_token"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["order_no"] == d["order_no"]
    assert body["items"][0]["product_name"] == "Mug"
    assert "shipment" in body


async def test_guest_lookup_rejects_wrong_or_missing_token(client, db_session,
                                                           monkeypatch):
    _, product = await _setup(db_session)
    d = await _guest_order(client, product, monkeypatch)
    # 只有订单号不足以访问（订单号含时间戳，可被枚举）
    for token in ("", "wrong-token", d["guest_token"][:-1] + "x"):
        r = await client.post("/v1/shop/guest/orders/lookup",
                              json={"order_no": d["order_no"],
                                    "token": token})
        assert r.status_code == 404


async def test_guest_token_cannot_open_other_order(client, db_session,
                                                   monkeypatch):
    _, product = await _setup(db_session)
    a = await _guest_order(client, product, monkeypatch, "a@guest.com")
    b = await _guest_order(client, product, monkeypatch, "b@guest.com")
    r = await client.post("/v1/shop/guest/orders/lookup",
                          json={"order_no": b["order_no"],
                                "token": a["guest_token"]})
    assert r.status_code == 404


async def test_member_order_not_reachable_via_guest_lookup(client, db_session,
                                                           monkeypatch):
    """已登录用户的订单没有令牌哈希，访客接口不得放行。"""
    _, product = await _setup(db_session)
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "priv@x.com", "priv-t")
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "qty": 1,
                                "address": ADDR})
    order = await db_session.get(Order, r.json()["order_id"])
    resp = await client.post("/v1/shop/guest/orders/lookup",
                             json={"order_no": order.order_no, "token": ""})
    assert resp.status_code == 404


# ---------- 访客取消 ----------
async def test_guest_can_cancel_unpaid_order(client, db_session, monkeypatch):
    _, product = await _setup(db_session)
    d = await _guest_order(client, product, monkeypatch)
    await db_session.refresh(product)
    assert product.stock == 9
    r = await client.post("/v1/shop/guest/orders/cancel",
                          json={"order_no": d["order_no"],
                                "token": d["guest_token"]})
    assert r.status_code == 200
    await db_session.refresh(product)
    assert product.stock == 10, "取消应回补库存"

    order = await db_session.get(Order, d["order_id"])
    order.status = "paid"
    await db_session.commit()
    r = await client.post("/v1/shop/guest/orders/cancel",
                          json={"order_no": d["order_no"],
                                "token": d["guest_token"]})
    assert r.status_code == 409


# ---------- 认领归户 ----------
async def test_guest_order_can_be_claimed_after_signup(client, db_session,
                                                       monkeypatch):
    _, product = await _setup(db_session)
    d = await _guest_order(client, product, monkeypatch)
    _, h = await _register(client, "claimer@x.com", "claimer-t")

    # 认领前「我的订单」里看不到
    assert (await client.get("/v1/shop/orders",
                             headers=h)).json()["orders"] == []

    r = await client.post("/v1/shop/orders/claim", headers=h,
                          json={"order_no": d["order_no"],
                                "token": d["guest_token"]})
    assert r.status_code == 200, r.text

    mine = (await client.get("/v1/shop/orders", headers=h)).json()["orders"]
    assert [o["order_no"] for o in mine] == [d["order_no"]]

    order = await db_session.get(Order, d["order_id"])
    assert order.user_id and order.guest_token_hash == ""
    item = await db_session.scalar(select(OrderItem).where(
        OrderItem.order_id == order.id))
    assert item.tenant_id == order.tenant_id, "订单行租户应随订单迁移"

    # 令牌已作废，旧链接不再可用
    assert (await client.post("/v1/shop/guest/orders/lookup",
                              json={"order_no": d["order_no"],
                                    "token": d["guest_token"]})
            ).status_code == 404


async def test_claim_rejects_already_owned_order(client, db_session,
                                                 monkeypatch):
    _, product = await _setup(db_session)
    d = await _guest_order(client, product, monkeypatch)
    _, h1 = await _register(client, "first@x.com", "first-t")
    await client.post("/v1/shop/orders/claim", headers=h1,
                      json={"order_no": d["order_no"],
                            "token": d["guest_token"]})
    _, h2 = await _register(client, "second@x.com", "second-t")
    r = await client.post("/v1/shop/orders/claim", headers=h2,
                          json={"order_no": d["order_no"],
                                "token": d["guest_token"]})
    assert r.status_code == 404      # 令牌已作废


async def test_claim_requires_login(client, db_session, monkeypatch):
    _, product = await _setup(db_session)
    d = await _guest_order(client, product, monkeypatch)
    r = await client.post("/v1/shop/orders/claim",
                          json={"order_no": d["order_no"],
                                "token": d["guest_token"]})
    assert r.status_code == 401


# ---------- 管理端可见性 ----------
async def test_admin_sees_guest_email_and_flag(client, db_session,
                                               monkeypatch):
    _, product = await _setup(db_session)
    d = await _guest_order(client, product, monkeypatch, "shown@guest.com")
    h = await _make_admin(client, db_session)
    orders = (await client.get("/v1/platform/orders",
                               headers=h)).json()["orders"]
    row = next(o for o in orders if o["order_no"] == d["order_no"])
    assert row["buyer_email"] == "shown@guest.com"
    assert row["is_guest"] is True
