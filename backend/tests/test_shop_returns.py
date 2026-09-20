"""退货 RMA：状态机、退货明细校验、收货入库、退款闭环。"""
import pytest
from sqlalchemy import select

from thor.domain.models import Tenant, User, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product, ProductVariant
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, ReturnRequest, ShippingZone
from MAPstore.backend.platform_services.shop_rma import (APPROVED, CANCELLED, RECEIVED,
                                            REFUNDED, REJECTED, REQUESTED,
                                            SHIPPED, InvalidReturnTransition,
                                            build_return_items,
                                            can_transition, ensure_transition,
                                            is_terminal,
                                            suggested_refund_cents)

pytestmark = pytest.mark.asyncio

ADDR = {"name": "John", "phone": "1", "country": "US", "state": "CA",
        "city": "LA", "line1": "1 Main St", "zip": "90001"}
RETURN_ADDR = {"name": "Warehouse", "country": "US", "city": "LA",
               "line1": "9 Depot Rd", "zip": "90002"}


# ---------- 状态机（纯函数） ----------
def test_transitions_follow_the_happy_path():
    assert can_transition(REQUESTED, APPROVED)
    assert can_transition(APPROVED, SHIPPED)
    assert can_transition(SHIPPED, RECEIVED)
    assert can_transition(RECEIVED, REFUNDED)


def test_transitions_cannot_skip_steps():
    """不能跳过收货直接退款——那正是"钱退了货没回来"的坑。"""
    assert not can_transition(APPROVED, REFUNDED)
    assert not can_transition(REQUESTED, RECEIVED)
    assert not can_transition(SHIPPED, REFUNDED)


def test_transitions_never_go_backwards():
    for a, b in [(APPROVED, REQUESTED), (SHIPPED, APPROVED),
                 (RECEIVED, SHIPPED), (REFUNDED, RECEIVED)]:
        assert not can_transition(a, b)


def test_terminal_states_accept_nothing():
    for s in (REFUNDED, REJECTED, CANCELLED):
        assert is_terminal(s)
        for target in (APPROVED, SHIPPED, RECEIVED, REFUNDED):
            assert not can_transition(s, target)


def test_cancel_only_before_shipping():
    assert can_transition(REQUESTED, CANCELLED)
    assert can_transition(APPROVED, CANCELLED)
    assert not can_transition(SHIPPED, CANCELLED)   # 货已寄出不能一撤了之


def test_ensure_transition_raises_with_context():
    with pytest.raises(InvalidReturnTransition) as e:
        ensure_transition(APPROVED, REFUNDED)
    assert e.value.current == APPROVED and e.value.target == REFUNDED


def test_unknown_status_allows_nothing():
    assert not can_transition("bogus", APPROVED)


# ---------- 退货明细 ----------
class _Item:
    def __init__(self, id, name, qty, price, sku=""):
        self.id, self.product_name, self.qty = id, name, qty
        self.unit_price_cents, self.variant_sku = price, sku


def test_empty_request_means_whole_order():
    items = [_Item("a", "Tee", 2, 2000, "TS-M"), _Item("b", "Mug", 1, 1000)]
    out = build_return_items(items, [])
    assert [(i["order_item_id"], i["qty"]) for i in out] == [("a", 2), ("b", 1)]
    assert out[0]["variant_sku"] == "TS-M"


def test_partial_return_keeps_only_requested_lines():
    items = [_Item("a", "Tee", 2, 2000), _Item("b", "Mug", 1, 1000)]
    out = build_return_items(items, [{"order_item_id": "a", "qty": 1}])
    assert len(out) == 1 and out[0]["qty"] == 1


def test_return_qty_cannot_exceed_ordered():
    items = [_Item("a", "Tee", 2, 2000)]
    with pytest.raises(ValueError, match="exceeds ordered"):
        build_return_items(items, [{"order_item_id": "a", "qty": 3}])
    # 重复提交同一行会累加后再判定，防止绕过上限
    with pytest.raises(ValueError, match="exceeds ordered"):
        build_return_items(items, [{"order_item_id": "a", "qty": 2},
                                   {"order_item_id": "a", "qty": 1}])


def test_return_rejects_foreign_item_and_bad_qty():
    items = [_Item("a", "Tee", 2, 2000)]
    with pytest.raises(ValueError, match="not in this order"):
        build_return_items(items, [{"order_item_id": "zzz", "qty": 1}])
    for bad in (0, -1):
        with pytest.raises(ValueError, match="positive"):
            build_return_items(items, [{"order_item_id": "a", "qty": bad}])


def test_suggested_refund_excludes_shipping():
    out = build_return_items([_Item("a", "Tee", 2, 2000)], [])
    assert suggested_refund_cents(out) == 4000


# ---------- 装配 ----------
async def _register(client, email, tenant):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email="rmaboss@x.com"):
    cred, _ = await _register(client, email, "rma-boss")
    u = await db_session.scalar(select(User).where(User.email == cred["email"]))
    u.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _setup(db_session, with_variant=False):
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
    product = Product(tenant_id=pt.id, name="Tee", price_cents=2000,
                      stock=0 if with_variant else 10, zone_id=zone.id,
                      payment_provider="stripe",
                      option_names=["Size"] if with_variant else [])
    db_session.add(product)
    await db_session.flush()
    variant = None
    if with_variant:
        variant = ProductVariant(tenant_id=pt.id, product_id=product.id,
                                 sku="TS-M", options={"Size": "M"}, stock=5)
        db_session.add(variant)
    await db_session.commit()
    return pt, product, variant


def _patch_stripe(monkeypatch, refunds=None):
    from MAPstore.backend.platform_services import stripe_shop

    def fake_init(self, api_key="", base_url="", timeout=20.0):
        self.api_key, self.base_url, self.timeout = "sk", "https://x", timeout

    async def fake_checkout(self, order_no, currency, items,
                            shipping_fee_cents, **kw):
        return {"id": "cs_1", "url": "https://checkout.test/c"}

    async def fake_refund(self, pi, reason="requested_by_customer",
                          amount_cents=0, **kwargs):
        if refunds is not None:
            refunds.append(amount_cents)
        return {"id": "re_rma", "status": "succeeded",
                "amount": amount_cents, "currency": "USD",
                "payment_intent": pi}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__", fake_init)
    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", fake_checkout)
    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund",
                        fake_refund)


async def _shipped_order(client, db_session, monkeypatch, headers, product,
                         variant=None, qty=2):
    _patch_stripe(monkeypatch)
    body = {"product_id": product.id, "qty": qty, "address": ADDR}
    if variant is not None:
        body["variant_id"] = variant.id
    r = await client.post("/v1/shop/orders", headers=headers, json=body)
    assert r.status_code == 200, r.text
    order = await db_session.get(Order, r.json()["order_id"])
    order.status = "shipped"
    order.waffo_order_id = "pi_rma"
    await db_session.commit()
    return order


# ---------- 买家发起 ----------
async def test_return_requires_shipped_or_delivered(client, db_session,
                                                    monkeypatch):
    _, product, _ = await _setup(db_session)
    _patch_stripe(monkeypatch)
    _, h = await _register(client, "rma1@x.com", "rma1")
    r = await client.post("/v1/shop/orders", headers=h,
                          json={"product_id": product.id, "qty": 1,
                                "address": ADDR})
    oid = r.json()["order_id"]
    resp = await client.post(f"/v1/shop/orders/{oid}/returns", headers=h,
                             json={"reason": "changed mind"})
    assert resp.status_code == 409 and "not returnable" in resp.text


async def test_return_request_snapshots_items_and_amount(client, db_session,
                                                         monkeypatch):
    _, product, _ = await _setup(db_session)
    _, h = await _register(client, "rma2@x.com", "rma2")
    order = await _shipped_order(client, db_session, monkeypatch, h, product)
    r = await client.post(f"/v1/shop/orders/{order.id}/returns", headers=h,
                          json={"reason": "damaged"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["status"] == REQUESTED and d["rma_no"].startswith("RMA-")
    assert d["items"][0]["qty"] == 2
    assert d["refund_amount_cents"] == 4000     # 仅商品价，不含运费


async def test_only_one_open_return_per_order(client, db_session, monkeypatch):
    _, product, _ = await _setup(db_session)
    _, h = await _register(client, "rma3@x.com", "rma3")
    order = await _shipped_order(client, db_session, monkeypatch, h, product)
    await client.post(f"/v1/shop/orders/{order.id}/returns", headers=h,
                      json={})
    r = await client.post(f"/v1/shop/orders/{order.id}/returns", headers=h,
                          json={})
    assert r.status_code == 409 and "already exists" in r.text


async def test_new_return_allowed_after_previous_terminal(client, db_session,
                                                          monkeypatch):
    _, product, _ = await _setup(db_session)
    _, h = await _register(client, "rma4@x.com", "rma4")
    order = await _shipped_order(client, db_session, monkeypatch, h, product)
    rid = (await client.post(f"/v1/shop/orders/{order.id}/returns",
                             headers=h, json={})).json()["id"]
    await client.post(f"/v1/shop/returns/{rid}/cancel", headers=h)
    r = await client.post(f"/v1/shop/orders/{order.id}/returns", headers=h,
                          json={})
    assert r.status_code == 200


async def test_cannot_return_someone_elses_order(client, db_session,
                                                 monkeypatch):
    _, product, _ = await _setup(db_session)
    _, owner = await _register(client, "rmaowner@x.com", "rmaowner")
    order = await _shipped_order(client, db_session, monkeypatch, owner,
                                 product)
    _, other = await _register(client, "rmaother@x.com", "rmaother")
    r = await client.post(f"/v1/shop/orders/{order.id}/returns", headers=other,
                          json={})
    assert r.status_code == 404


# ---------- 完整闭环 ----------
async def test_full_rma_lifecycle_restocks_then_refunds(client, db_session,
                                                        monkeypatch):
    _, product, variant = await _setup(db_session, with_variant=True)
    refunds = []
    _, h = await _register(client, "rma5@x.com", "rma5")
    order = await _shipped_order(client, db_session, monkeypatch, h, product,
                                 variant, qty=2)
    _patch_stripe(monkeypatch, refunds)
    await db_session.refresh(variant)
    assert variant.stock == 3          # 5 - 2

    rid = (await client.post(f"/v1/shop/orders/{order.id}/returns", headers=h,
                             json={"reason": "too small"})).json()["id"]
    padm = await _make_admin(client, db_session)

    # 批准必须给退货地址，否则买家不知道往哪寄
    bad = await client.post(f"/v1/platform/returns/{rid}/approve",
                            headers=padm, json={})
    assert bad.status_code == 400 and "return_address" in bad.text

    r = await client.post(f"/v1/platform/returns/{rid}/approve", headers=padm,
                          json={"return_address": RETURN_ADDR})
    assert r.status_code == 200 and r.json()["status"] == APPROVED

    # 批准阶段不得动库存、不得退款
    await db_session.refresh(variant)
    assert variant.stock == 3 and refunds == []

    r = await client.post(f"/v1/shop/returns/{rid}/ship", headers=h,
                          json={"carrier": "USPS", "tracking_no": "RT123"})
    assert r.status_code == 200 and r.json()["status"] == SHIPPED

    # 未收货不许退款
    early = await client.post(f"/v1/platform/returns/{rid}/refund",
                              headers=padm)
    assert early.status_code == 409

    r = await client.post(f"/v1/platform/returns/{rid}/receive", headers=padm)
    assert r.status_code == 200 and r.json()["restocked_units"] == 2
    await db_session.refresh(variant)
    assert variant.stock == 5, "收货才回补库存，且要补到 SKU"

    r = await client.post(f"/v1/platform/returns/{rid}/refund", headers=padm)
    assert r.status_code == 200 and r.json()["status"] == REFUNDED
    assert refunds == [4000], "按退货明细金额退款"

    await db_session.refresh(order)
    assert order.refunded_cents == 4000
    # 退款阶段不得二次回补库存
    await db_session.refresh(variant)
    assert variant.stock == 5


async def test_receive_without_restock_flag_keeps_stock(client, db_session,
                                                        monkeypatch):
    """残损件退回不入库：restock=False 时不补库存。"""
    _, product, _ = await _setup(db_session)
    _, h = await _register(client, "rma6@x.com", "rma6")
    order = await _shipped_order(client, db_session, monkeypatch, h, product)
    await db_session.refresh(product)
    stock_after_order = product.stock

    rid = (await client.post(f"/v1/shop/orders/{order.id}/returns", headers=h,
                             json={})).json()["id"]
    padm = await _make_admin(client, db_session, "rmaboss2@x.com")
    await client.post(f"/v1/platform/returns/{rid}/approve", headers=padm,
                      json={"return_address": RETURN_ADDR, "restock": False})
    await client.post(f"/v1/shop/returns/{rid}/ship", headers=h,
                      json={"carrier": "USPS", "tracking_no": "X"})
    r = await client.post(f"/v1/platform/returns/{rid}/receive", headers=padm)
    assert r.json()["restocked_units"] == 0
    await db_session.refresh(product)
    assert product.stock == stock_after_order


async def test_partial_return_restocks_only_returned_qty(client, db_session,
                                                         monkeypatch):
    _, product, _ = await _setup(db_session)
    _, h = await _register(client, "rma7@x.com", "rma7")
    order = await _shipped_order(client, db_session, monkeypatch, h, product,
                                 qty=3)
    await db_session.refresh(product)
    assert product.stock == 7
    item = await db_session.scalar(select(OrderItem).where(
        OrderItem.order_id == order.id))

    rid = (await client.post(f"/v1/shop/orders/{order.id}/returns", headers=h,
                             json={"items": [{"order_item_id": item.id,
                                              "qty": 1}]})).json()["id"]
    padm = await _make_admin(client, db_session, "rmaboss3@x.com")
    await client.post(f"/v1/platform/returns/{rid}/approve", headers=padm,
                      json={"return_address": RETURN_ADDR})
    await client.post(f"/v1/shop/returns/{rid}/ship", headers=h,
                      json={"carrier": "USPS", "tracking_no": "Y"})
    r = await client.post(f"/v1/platform/returns/{rid}/receive", headers=padm)
    assert r.json()["restocked_units"] == 1
    await db_session.refresh(product)
    assert product.stock == 8


async def test_rejected_return_stops_the_flow(client, db_session, monkeypatch):
    _, product, _ = await _setup(db_session)
    _, h = await _register(client, "rma8@x.com", "rma8")
    order = await _shipped_order(client, db_session, monkeypatch, h, product)
    rid = (await client.post(f"/v1/shop/orders/{order.id}/returns", headers=h,
                             json={})).json()["id"]
    padm = await _make_admin(client, db_session, "rmaboss4@x.com")
    r = await client.post(f"/v1/platform/returns/{rid}/reject", headers=padm,
                          json={"note": "outside return window"})
    assert r.status_code == 200 and r.json()["status"] == REJECTED
    # 终态后任何推进都被拒
    assert (await client.post(f"/v1/shop/returns/{rid}/ship", headers=h,
                              json={"carrier": "X", "tracking_no": "1"})
            ).status_code == 409
    assert (await client.post(f"/v1/platform/returns/{rid}/receive",
                              headers=padm)).status_code == 409


async def test_buyer_cannot_cancel_after_shipping(client, db_session,
                                                  monkeypatch):
    _, product, _ = await _setup(db_session)
    _, h = await _register(client, "rma9@x.com", "rma9")
    order = await _shipped_order(client, db_session, monkeypatch, h, product)
    rid = (await client.post(f"/v1/shop/orders/{order.id}/returns", headers=h,
                             json={})).json()["id"]
    padm = await _make_admin(client, db_session, "rmaboss5@x.com")
    await client.post(f"/v1/platform/returns/{rid}/approve", headers=padm,
                      json={"return_address": RETURN_ADDR})
    await client.post(f"/v1/shop/returns/{rid}/ship", headers=h,
                      json={"carrier": "USPS", "tracking_no": "Z"})
    r = await client.post(f"/v1/shop/returns/{rid}/cancel", headers=h)
    assert r.status_code == 409


async def test_returns_visible_to_buyer_and_admin(client, db_session,
                                                  monkeypatch):
    _, product, _ = await _setup(db_session)
    _, h = await _register(client, "rma10@x.com", "rma10")
    order = await _shipped_order(client, db_session, monkeypatch, h, product)
    await client.post(f"/v1/shop/orders/{order.id}/returns", headers=h,
                      json={"reason": "wrong size"})
    mine = (await client.get("/v1/shop/returns", headers=h)).json()["returns"]
    assert len(mine) == 1 and mine[0]["reason"] == "wrong size"

    padm = await _make_admin(client, db_session, "rmaboss6@x.com")
    rows = (await client.get("/v1/platform/returns",
                             headers=padm)).json()["returns"]
    assert rows[0]["buyer_email"] == "rma10@x.com"
    assert rows[0]["order_no"] == order.order_no


async def test_returns_require_platform_admin(client, db_session):
    _, h = await _register(client, "rmaplain@x.com", "rmaplain")
    assert (await client.get("/v1/platform/returns",
                             headers=h)).status_code == 403
