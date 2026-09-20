"""访客工单：免登录下单的买家凭订单令牌报修、追问、重开。

访客本来能下单却开不了工单——出了问题只能干等。这里凭订单令牌开工单，
不另发一套凭据，令牌的强度与查单一致。
"""
import pytest
from sqlalchemy import select

from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant, User
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import ShippingZone
from MAPstore.backend.domain.support_models import SupportTicket
from MAPstore.services.shop_support import support_flow as flow

pytestmark = pytest.mark.asyncio

ADDR = {"name": "John", "phone": "1", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}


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


def _patch_stripe(monkeypatch):
    from MAPstore.backend.platform_services import stripe_shop

    def fake_init(self, api_key="", base_url="", timeout=20.0):
        self.api_key, self.base_url, self.timeout = "sk", "https://x", timeout

    async def fake(self, order_no, currency, items, shipping_fee_cents, **kw):
        return {"id": "cs_1", "url": "https://checkout.test/c"}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__", fake_init)
    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", fake)


async def _guest_order(client, db_session, monkeypatch):
    _, product = await _setup(db_session)
    _patch_stripe(monkeypatch)
    r = await client.post("/v1/shop/orders",
                          json={"product_id": product.id, "qty": 1,
                                "address": ADDR,
                                "guest_email": "buyer@guest.com"})
    assert r.status_code == 200, r.text
    d = r.json()
    return d["order_no"], d["guest_token"]


async def _open(client, order_no, token, subject="包裹没有更新"):
    return await client.post("/v1/support/guest/tickets", json={
        "order_no": order_no, "token": token,
        "subject": subject, "body": "已经一周没有物流更新了"})


async def test_guest_can_open_and_track_a_ticket(client, db_session,
                                                 monkeypatch):
    order_no, token = await _guest_order(client, db_session, monkeypatch)
    r = await _open(client, order_no, token)
    assert r.status_code == 200, r.text
    t = r.json()
    assert t["status"] == flow.OPEN and t["is_guest"] is True
    assert t["order_no"] == order_no          # 工单自带订单号，客服不用人工翻
    assert t["messages"][0]["author_kind"] == "customer"

    look = await client.post("/v1/support/guest/tickets/lookup",
                             json={"order_no": order_no, "token": token})
    assert look.status_code == 200 and look.json()["id"] == t["id"]


async def test_guest_endpoints_survive_a_stale_bearer_header(client, db_session,
                                                             monkeypatch):
    """门面的 api() 未登录时仍会带 `Authorization: Bearer null`。

    只要访客接口挂了任何鉴权依赖，这个头就会被当成"带了无效凭据"直接 401，
    访客报修整条路不通——而后端单测不带头，根本发现不了。
    """
    order_no, token = await _guest_order(client, db_session, monkeypatch)
    stale = {"Authorization": "Bearer null"}
    r = await client.post("/v1/support/guest/tickets", headers=stale, json={
        "order_no": order_no, "token": token,
        "subject": "包裹没有更新", "body": "已经一周没有物流更新了"})
    assert r.status_code == 200, r.text

    for path in ("lookup", "reopen"):
        rr = await client.post(f"/v1/support/guest/tickets/{path}",
                               headers=stale,
                               json={"order_no": order_no, "token": token})
        assert rr.status_code != 401, f"{path} 被过期 bearer 头挡住了"
    rr = await client.post("/v1/support/guest/tickets/reply", headers=stale,
                           json={"order_no": order_no, "token": token,
                                 "body": "追问一下"})
    assert rr.status_code == 200, rr.text


async def test_wrong_or_missing_token_is_rejected(client, db_session,
                                                  monkeypatch):
    """订单号含时间戳可被枚举，令牌才是凭据。"""
    order_no, token = await _guest_order(client, db_session, monkeypatch)
    assert (await _open(client, order_no, "wrong-token")).status_code == 404
    await _open(client, order_no, token)
    assert (await client.post("/v1/support/guest/tickets/lookup",
                              json={"order_no": order_no,
                                    "token": "wrong"})).status_code == 404


async def test_guest_reply_and_reopen(client, db_session, monkeypatch):
    order_no, token = await _guest_order(client, db_session, monkeypatch)
    t = (await _open(client, order_no, token)).json()

    r = await client.post("/v1/support/guest/tickets/reply", json={
        "order_no": order_no, "token": token, "body": "还是没有更新"})
    assert r.status_code == 200 and r.json()["message_count"] == 2

    ticket = await db_session.scalar(select(SupportTicket).where(
        SupportTicket.id == t["id"]))
    ticket.status = flow.CLOSED
    await db_session.commit()

    blocked = await client.post("/v1/support/guest/tickets/reply", json={
        "order_no": order_no, "token": token, "body": "问题还在"})
    assert blocked.status_code == 409

    reopened = await client.post("/v1/support/guest/tickets/reopen",
                                 json={"order_no": order_no, "token": token})
    assert reopened.status_code == 200 and reopened.json()["status"] == flow.OPEN


async def test_platform_agent_can_answer_a_guest_ticket(client, db_session,
                                                        monkeypatch):
    order_no, token = await _guest_order(client, db_session, monkeypatch)
    t = (await _open(client, order_no, token)).json()

    cred = {"email": "gdesk@x.com", "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": "guest-desk"})
    u = await db_session.scalar(select(User).where(User.email == cred["email"]))
    u.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    agent = {"Authorization": f"Bearer {tok}"}

    r = await client.post(f"/v1/support/tickets/{t['id']}/messages",
                          headers=agent, json={"body": "已联系承运商核实"})
    assert r.status_code == 200
    assert r.json()["messages"][-1]["author_kind"] == "agent"

    # 客服回复后访客再查，应能看到这条
    look = await client.post("/v1/support/guest/tickets/lookup",
                             json={"order_no": order_no, "token": token})
    assert look.json()["messages"][-1]["body"] == "已联系承运商核实"
