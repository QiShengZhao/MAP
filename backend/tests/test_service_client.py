"""service_client 双态验证：本地直查与 HTTP RPC 两条通道必须给出同样的答案。

远端路径不打桩业务逻辑：把 httpx 出口接到聚合 app 的 ASGITransport 上，
请求真实经过 /internal/* 端点（含 X-Internal-Token 鉴权、Pydantic 校验、
快照序列化），等价于两个进程间的调用，只是省了网卡。
"""
import httpx
import pytest
from sqlalchemy import select

from app.config import settings
from app.domain.models import (Order, OrderItem, Product, ProductVariant,
                               Tenant, User)
from app.infra.service_client import (CatalogClient, OrderClient,
                                      PlatformClient)


@pytest.fixture
def rpc_via_main_app(client, monkeypatch):
    """把 service_client 的 httpx 出口接到聚合 app 上（复用 client fixture
    的 DB/Redis monkeypatch，这样 /internal 端点查的就是本测试的库）。"""
    from app import main

    real = httpx.AsyncClient

    def fake_async_client(**kw):
        kw.pop("transport", None)
        return real(transport=httpx.ASGITransport(app=main.app), **kw)

    monkeypatch.setattr("app.infra.service_client.httpx.AsyncClient",
                        fake_async_client)
    monkeypatch.setattr(settings, "PLATFORM_SERVICE_URL", "http://platform-svc")
    monkeypatch.setattr(settings, "CATALOG_SERVICE_URL", "http://catalog-svc")
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "http://order-svc")


async def _seed(db):
    t = Tenant(name="svc-t", slug="svc-t")
    db.add(t)
    await db.flush()
    u = User(email="buyer@svc.test", password_hash="x", display_name="Buyer",
             is_platform_admin=True)
    db.add(u)
    await db.flush()
    p = Product(tenant_id=t.id, name="Widget", price_cents=1000, stock=7)
    db.add(p)
    await db.flush()
    v = ProductVariant(tenant_id=t.id, product_id=p.id, sku="W-BK",
                       options={"Color": "Black"}, stock=3)
    db.add(v)
    o = Order(tenant_id=t.id, user_id=u.id, order_no="SHOP-SVC-1",
              status="delivered", subtotal_cents=1000, total_cents=1000)
    db.add(o)
    await db.flush()
    it = OrderItem(tenant_id=t.id, order_id=o.id, product_id=p.id,
                   product_name="Widget", unit_price_cents=1000, qty=1)
    db.add(it)
    await db.commit()
    return {"tenant": t, "user": u, "product": p, "variant": v,
            "order": o, "item": it}


@pytest.mark.parametrize("mode", ["local", "remote"])
async def test_both_transports_agree(mode, client, db_session, request,
                                     monkeypatch):
    if mode == "remote":
        request.getfixturevalue("rpc_via_main_app")
    seed = await _seed(db_session)
    platform, catalog, order = (PlatformClient(), CatalogClient(),
                                OrderClient())
    assert (platform.remote and catalog.remote and order.remote) \
        == (mode == "remote")

    user = await platform.user_brief(seed["user"].id, db=db_session)
    assert user["email"] == "buyer@svc.test"
    assert user["is_platform_admin"] is True and user["exists"] is True

    products = await catalog.products_brief([seed["product"].id],
                                            db=db_session)
    snap = products[seed["product"].id]
    assert snap.name == "Widget" and snap.price_cents == 1000

    variants = await catalog.variants_brief([seed["product"].id],
                                            db=db_session)
    assert [v.sku for v in variants[seed["product"].id]] == ["W-BK"]

    nos = await order.order_nos([seed["order"].id], db=db_session)
    assert nos == {seed["order"].id: "SHOP-SVC-1"}

    items = await order.delivered_items(seed["user"].id, db=db_session)
    assert [i["order_no"] for i in items] == ["SHOP-SVC-1"]

    info = await order.review_item(seed["item"].id, seed["user"].id,
                                   db=db_session)
    assert info and info["delivered"] is True
    # 别人的订单行拿不到（归属校验在 order 域内做）
    assert await order.review_item(seed["item"].id, "someone-else",
                                   db=db_session) is None


async def test_internal_endpoints_require_token(client):
    r = await client.post("/internal/catalog/products-brief",
                          json={"product_ids": ["x"]})
    assert r.status_code in (403, 422)   # 缺头 422 / 错头 403，都进不来
    r = await client.post("/internal/catalog/products-brief",
                          json={"product_ids": ["x"]},
                          headers={"X-Internal-Token": "wrong"})
    assert r.status_code == 403
    r = await client.get("/internal/platform/tenant",
                         headers={"X-Internal-Token": settings.INTERNAL_TOKEN})
    assert r.status_code == 200 and r.json()["tenant_id"]


async def test_stock_adjust_is_atomic_and_reversible(client, db_session):
    seed = await _seed(db_session)
    catalog = CatalogClient()
    pid, vid = seed["product"].id, seed["variant"].id

    # 整批扣减：主档 2 + 规格 1
    ok = await catalog.adjust_stock(
        [{"product_id": pid, "variant_id": "", "qty": 2},
         {"product_id": pid, "variant_id": vid, "qty": 1}], db=db_session)
    assert ok
    await db_session.commit()
    assert (await db_session.get(Product, pid)).stock == 5
    assert (await db_session.get(ProductVariant, vid)).stock == 2

    # 任一行不足 → 整批失败，已扣的行随回滚还原
    ok = await catalog.adjust_stock(
        [{"product_id": pid, "variant_id": "", "qty": 1},
         {"product_id": pid, "variant_id": vid, "qty": 99}], db=db_session)
    assert not ok
    await db_session.rollback()
    assert (await db_session.get(Product, pid)).stock == 5

    # 回补（取消/退款补偿路径）
    ok = await catalog.adjust_stock(
        [{"product_id": pid, "variant_id": "", "qty": 2},
         {"product_id": pid, "variant_id": vid, "qty": 1}],
        release=True, db=db_session)
    assert ok
    await db_session.commit()
    assert (await db_session.get(Product, pid)).stock == 7
    assert (await db_session.get(ProductVariant, vid)).stock == 3


async def test_remote_stock_adjust_idempotency(client, db_session,
                                               rpc_via_main_app):
    seed = await _seed(db_session)
    catalog = CatalogClient()
    pid = seed["product"].id
    line = [{"product_id": pid, "variant_id": "", "qty": 2}]

    assert await catalog.adjust_stock(line, idempotency_key="pay-1")
    # 同一幂等键重放：返回成功但不重复扣减
    assert await catalog.adjust_stock(line, idempotency_key="pay-1")
    # 远端在自己的会话里提交，刷新本地身份映射后再断言
    db_session.expire_all()
    assert (await db_session.get(Product, pid)).stock == 5
