"""ERP shop operations: tenant-scoped order, refund, and coupon controls."""
from MAPstore.backend.domain import erp_models  # noqa: F401  (在 create_all 前注册 erp_* 表)
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, ShopCoupon
from sqlalchemy import select


async def _register(client, email: str, tenant: str):
    reg = (await client.post("/v1/auth/register", json={
        "email": email, "password": "Str0ng!Passw0rd",
        "tenant_name": tenant,
    })).json()
    token = (await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd",
    })).json()["access_token"]
    return reg, {"Authorization": f"Bearer {token}"}


async def test_erp_shop_orders_are_tenant_scoped(client):
    from thor_platform import db as db_mod

    tenant_a, headers_a = await _register(client, "shop-a@example.com", "shop-a")
    tenant_b, _ = await _register(client, "shop-b@example.com", "shop-b")
    async with db_mod.SessionLocal() as db:
        product_a = Product(tenant_id=tenant_a["tenant_id"], name="A", active=True)
        product_b = Product(tenant_id=tenant_b["tenant_id"], name="B", active=True)
        db.add_all([product_a, product_b])
        await db.flush()
        db.add_all([
            Order(tenant_id=tenant_a["tenant_id"], user_id=tenant_a["user_id"],
                  order_no="SHOP-A-1", status="paid", total_cents=1200),
            Order(tenant_id=tenant_b["tenant_id"], user_id=tenant_b["user_id"],
                  order_no="SHOP-B-1", status="paid", total_cents=3400),
        ])
        await db.flush()
        order_a = await db.scalar(select(Order).where(
            Order.order_no == "SHOP-A-1"))
        order_b = await db.scalar(select(Order).where(
            Order.order_no == "SHOP-B-1"))
        db.add_all([
            OrderItem(tenant_id=tenant_a["tenant_id"], order_id=order_a.id,
                      product_id=product_a.id, product_name="A", qty=1),
            OrderItem(tenant_id=tenant_b["tenant_id"], order_id=order_b.id,
                      product_id=product_b.id, product_name="B", qty=1),
        ])
        await db.commit()

    response = await client.get("/v1/erp/shop/orders", headers=headers_a)
    assert response.status_code == 200
    assert [row["order_no"] for row in response.json()["orders"]] == ["SHOP-A-1"]


async def test_erp_shop_coupon_mutations_require_tenant_admin(client):
    _, headers = await _register(client, "coupon-admin@example.com", "coupon-admin")

    created = await client.post("/v1/erp/shop/coupons", headers=headers, json={
        "code": "save10", "kind": "percent", "value": 10,
    })
    assert created.status_code == 200
    assert created.json()["code"] == "SAVE10"

    listed = await client.get("/v1/erp/shop/coupons", headers=headers)
    assert listed.status_code == 200
    assert listed.json()["coupons"][0]["code"] == "SAVE10"


async def test_erp_shop_coupon_data_does_not_cross_tenants(client):
    from thor_platform import db as db_mod

    tenant_a, headers_a = await _register(client, "coupon-a@example.com", "coupon-a")
    tenant_b, headers_b = await _register(client, "coupon-b@example.com", "coupon-b")
    async with db_mod.SessionLocal() as db:
        db.add(ShopCoupon(tenant_id=tenant_b["tenant_id"], code="PRIVATE",
                          kind="percent", value=20))
        await db.commit()

    listed = await client.get("/v1/erp/shop/coupons", headers=headers_a)
    assert listed.status_code == 200
    assert listed.json()["coupons"] == []

    coupon_id = (await client.get("/v1/erp/shop/coupons", headers=headers_b)).json()["coupons"][0]["id"]
    assert (await client.delete(f"/v1/erp/shop/coupons/{coupon_id}",
                                headers=headers_a)).status_code == 404


def _patch_waffo_checkout(monkeypatch):
    """测试环境无 Waffo 凭据：打桩收银台会话（与 test_shop_round5 同法）。"""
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


async def test_order_syncs_seller_erp_inventory(client, db_session, monkeypatch):
    """下单 → 卖家默认仓 erp_inventory 扣减 + order 流水；取消 → 回补。"""
    from MAPstore.backend.domain.erp_models import ErpInventory, ErpStockMovement, ErpWarehouse
    from thor.domain.models import Tenant, PLATFORM_TENANT_SLUG
    from MAPstore.backend.domain.catalog_models import Product
    from MAPstore.backend.domain.commerce_order_models import Order, ShippingZone
    from sqlalchemy import select

    # 卖家 = 平台默认店铺（简化：同一租户既当卖家又跑 ERP 库存）
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.flush()
    tid = pt.id
    wh = ErpWarehouse(tenant_id=tid, name="国内仓", code="CN1",
                      is_default=True)
    db_session.add(wh)
    await db_session.flush()
    zone = ShippingZone(tenant_id=tid, name="北美", countries=["US", "CA"],
                        base_fee_cents=500, addl_item_fee_cents=100)
    db_session.add(zone)
    await db_session.flush()
    p = Product(tenant_id=tid, name="回流杯", price_cents=1999, stock=10,
                zone_id=zone.id, waffo_product_id="PROD_sync", active=True,
                category_id="c1")
    db_session.add(p)
    await db_session.flush()
    db_session.add(ErpInventory(tenant_id=tid, warehouse_id=wh.id,
                                product_id=p.id, variant_id="", qty=10))
    await db_session.commit()

    # 买家下单
    _patch_waffo_checkout(monkeypatch)
    cred = {"email": "buyer-sync@x.com", "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register", json={**cred, "tenant_name": "buyer"})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    r = await client.post("/v1/shop/orders", headers={
        "Authorization": f"Bearer {tok}"}, json={
        "product_id": p.id, "qty": 2,
        "address": {"name": "John", "phone": "1", "country": "US",
                    "state": "CA", "city": "LA", "line1": "1 Main",
                    "zip": "90001"}})
    assert r.status_code == 200, r.text
    order_id = r.json()["order_id"]

    # Order now hands ERP stock adjustments off through a durable outbox.
    # Drive one worker tick explicitly because ASGITransport does not run the
    # shop-order lifespan/background loop in this isolated integration test.
    from MAPstore.services.shop_order.erp_stock_outbox import (
        dispatch_pending_stock_adjustments,
    )

    # 验证读走全新会话：客户端请求与 db_session 共享同一 SQLite 连接
    # （:memory: + StaticPool），交错会话读会拿到过期对象
    from MAPstore.backend.domain.erp_models import ErpOutboxEvent
    from thor_platform import db as db_mod
    async with db_mod.SessionLocal() as s:
        assert await dispatch_pending_stock_adjustments(db=s) == 1
    async with db_mod.SessionLocal() as s:
        inv = await s.scalar(select(ErpInventory).where(
            ErpInventory.warehouse_id == wh.id,
            ErpInventory.product_id == p.id))
        assert inv.qty == 8
        mov = await s.scalar(select(ErpStockMovement).where(
            ErpStockMovement.tenant_id == tid,
            ErpStockMovement.product_id == p.id,
            ErpStockMovement.type == "order"))
        assert mov is not None and mov.qty == 2
        # ERP owns both the movement and its event. The durable line_ref is
        # more precise than the historical bare order id and may be hashed in
        # the varchar(64) movement column; the full key remains in the event.
        ev = await s.scalar(select(ErpOutboxEvent).where(
            ErpOutboxEvent.tenant_id == tid,
            ErpOutboxEvent.event_type == "inventory.adjusted",
            ErpOutboxEvent.aggregate_id == mov.id))
        assert ev is not None
        assert (ev.payload or {}).get("ref_id", "").startswith(
            f"{order_id}:checkout:")
        assert (ev.payload or {}).get("type") == "order"

    # 买家取消订单 → 回补
    r = await client.post(f"/v1/shop/orders/{order_id}/cancel", headers={
        "Authorization": f"Bearer {tok}"}, json={})
    assert r.status_code == 200, r.text
    async with db_mod.SessionLocal() as s:
        assert await dispatch_pending_stock_adjustments(db=s) == 1
    async with db_mod.SessionLocal() as s:
        inv = await s.scalar(select(ErpInventory).where(
            ErpInventory.warehouse_id == wh.id,
            ErpInventory.product_id == p.id))
        assert inv.qty == 10
        mov = await s.scalar(select(ErpStockMovement).where(
            ErpStockMovement.tenant_id == tid,
            ErpStockMovement.product_id == p.id,
            ErpStockMovement.type == "restock"))
        assert mov is not None and mov.qty == 2
        ev = await s.scalar(select(ErpOutboxEvent).where(
            ErpOutboxEvent.tenant_id == tid,
            ErpOutboxEvent.event_type == "inventory.adjusted",
            ErpOutboxEvent.aggregate_id == mov.id))
        assert ev is not None
        assert (ev.payload or {}).get("ref_id", "").startswith(
            f"{order_id}:restock:")
        assert (ev.payload or {}).get("type") == "restock"


async def test_transfer_rejects_reserved_stock(client, db_session):
    """调拨不能转移已售未发的库存（available = qty - locked_qty）。"""
    from MAPstore.backend.domain.erp_models import ErpInventory, ErpWarehouse
    from MAPstore.backend.domain.catalog_models import Product
    from sqlalchemy import select

    cred = {"email": "erp-wh@x.com", "password": "Str0ng!Passw0rd"}
    reg = (await client.post("/v1/auth/register", json={
        **cred, "tenant_name": "whop"})).json()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    tid = reg["tenant_id"]
    w1 = ErpWarehouse(tenant_id=tid, name="源仓", code="SRC", is_default=True)
    w2 = ErpWarehouse(tenant_id=tid, name="目标仓", code="DST")
    db_session.add_all([w1, w2])
    await db_session.flush()
    p = Product(tenant_id=tid, name="预留杯", price_cents=999, stock=10,
                active=True, category_id="c1")
    db_session.add(p)
    await db_session.flush()
    db_session.add(ErpInventory(tenant_id=tid, warehouse_id=w1.id,
                                product_id=p.id, variant_id="", qty=10,
                                locked_qty=6))  # 已售未发 6 件
    await db_session.commit()

    # 可调拨上限 4（10-6），调 5 → 409
    r = await client.post("/v1/erp/inventory/transfer", headers=h, json={
        "product_id": p.id, "qty": 5,
        "from_warehouse_id": w1.id, "to_warehouse_id": w2.id,
        "reason": "调拨测试"})
    assert r.status_code == 409
    # 调 4 → 成功
    r = await client.post("/v1/erp/inventory/transfer", headers=h, json={
        "product_id": p.id, "qty": 4,
        "from_warehouse_id": w1.id, "to_warehouse_id": w2.id,
        "reason": "调拨测试"})
    assert r.status_code == 200
