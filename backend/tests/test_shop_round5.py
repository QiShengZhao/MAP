"""商城第五轮完善：买家撤销退款申请 + 商品图片 ETag/304 缓存。"""
import pytest
from sqlalchemy import select

from thor.domain.models import Tenant, User, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product, ShopImage
from MAPstore.backend.domain.commerce_order_models import Order, RefundRequest, ShippingZone

pytestmark = pytest.mark.asyncio

ADDR = {"name": "John", "phone": "123", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant_name})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session):
    cred, h = await _register(client, "r5boss@x.com", "r5-boss")
    user = await db_session.scalar(select(User).where(
        User.email == cred["email"]))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _setup_shop(db_session):
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
    zone = ShippingZone(tenant_id=pt.id, name="北美", countries=["US", "CA"],
                        base_fee_cents=500, addl_item_fee_cents=100)
    db_session.add(zone)
    await db_session.flush()
    product = Product(tenant_id=pt.id, name="测试杯子", price_cents=1999,
                      stock=3, zone_id=zone.id, waffo_product_id="PROD_test")
    db_session.add(product)
    await db_session.commit()
    return zone, product


def _patch_checkout(monkeypatch):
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


async def _paid_order(client, db_session, monkeypatch, headers, product):
    """下单并直接置为已支付，返回 order_id。"""
    _patch_checkout(monkeypatch)
    r = await client.post("/v1/shop/orders", headers=headers,
                          json={"product_id": product.id, "qty": 1,
                                "address": ADDR})
    assert r.status_code == 200, r.text
    order_id = r.json()["order_id"]
    order = await db_session.get(Order, order_id)
    order.status = "paid"
    await db_session.commit()
    return order_id


# ---------- 撤销退款申请 ----------
async def test_cancel_refund_request_full_flow(client, db_session, monkeypatch):
    _, product = await _setup_shop(db_session)
    _, h = await _register(client, "buyer-r5@x.com", "buyer-r5")
    order_id = await _paid_order(client, db_session, monkeypatch, h, product)

    # 无待审批申请时撤销 → 409
    r = await client.post(f"/v1/shop/orders/{order_id}/refund-request/cancel",
                          headers=h)
    assert r.status_code == 409

    # 发起申请 → 撤销成功
    r = await client.post(f"/v1/shop/orders/{order_id}/refund-request",
                          headers=h, json={"reason": "不想要了"})
    assert r.status_code == 200
    r = await client.post(f"/v1/shop/orders/{order_id}/refund-request/cancel",
                          headers=h)
    assert r.status_code == 200 and r.json()["status"] == "withdrawn"

    # 订单列表展示 withdrawn；订单状态不受影响仍为 paid
    orders = (await client.get("/v1/shop/orders", headers=h)).json()["orders"]
    mine = next(o for o in orders if o["id"] == order_id)
    assert mine["refund_request"] == "withdrawn"
    assert mine["status"] == "paid"

    # 撤销后可重新发起
    r = await client.post(f"/v1/shop/orders/{order_id}/refund-request",
                          headers=h, json={"reason": "再次申请"})
    assert r.status_code == 200
    rrs = (await db_session.scalars(select(RefundRequest).where(
        RefundRequest.order_id == order_id))).all()
    assert sorted(x.status for x in rrs) == ["pending", "withdrawn"]


async def test_cancel_refund_request_not_my_order(client, db_session,
                                                  monkeypatch):
    _, product = await _setup_shop(db_session)
    _, h1 = await _register(client, "owner-r5@x.com", "owner-r5")
    order_id = await _paid_order(client, db_session, monkeypatch, h1, product)
    await client.post(f"/v1/shop/orders/{order_id}/refund-request",
                      headers=h1, json={"reason": "x"})

    _, h2 = await _register(client, "other-r5@x.com", "other-r5")
    r = await client.post(f"/v1/shop/orders/{order_id}/refund-request/cancel",
                          headers=h2)
    assert r.status_code == 404


async def test_admin_cannot_approve_withdrawn_request(client, db_session,
                                                      monkeypatch):
    _, product = await _setup_shop(db_session)
    _, h = await _register(client, "buyer-r5b@x.com", "buyer-r5b")
    order_id = await _paid_order(client, db_session, monkeypatch, h, product)
    r = await client.post(f"/v1/shop/orders/{order_id}/refund-request",
                          headers=h, json={"reason": "x"})
    rr_id = r.json()["refund_request_id"]
    await client.post(f"/v1/shop/orders/{order_id}/refund-request/cancel",
                      headers=h)

    padm = await _make_admin(client, db_session)
    assert (await client.post(f"/v1/platform/refund-requests/{rr_id}/approve",
                              headers=padm)).status_code == 409
    assert (await client.post(f"/v1/platform/refund-requests/{rr_id}/reject",
                              headers=padm)).status_code == 409


# ---------- 商品图片 ETag / 304 ----------
async def test_shop_image_etag_and_304(client, db_session):
    img = ShopImage(mime="image/png", size=4, data=b"\x89PNG")
    db_session.add(img)
    await db_session.commit()

    r = await client.get(f"/v1/shop/images/{img.id}")
    assert r.status_code == 200
    assert r.headers["etag"] == f'"{img.id}"'
    assert "immutable" in r.headers["cache-control"]
    assert r.content == b"\x89PNG"

    r304 = await client.get(f"/v1/shop/images/{img.id}",
                            headers={"If-None-Match": f'"{img.id}"'})
    assert r304.status_code == 304
    assert r304.content == b""

    # ETag 不匹配仍正常返回内容
    r200 = await client.get(f"/v1/shop/images/{img.id}",
                            headers={"If-None-Match": '"other"'})
    assert r200.status_code == 200
