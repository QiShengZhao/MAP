"""service_client 双态验证：本地直查与 HTTP RPC 两条通道必须给出同样的答案。

远端路径不打桩业务逻辑：把 httpx 出口接到聚合 app 的 ASGITransport 上，
请求真实经过 /internal/* 端点（含 X-Internal-Token 鉴权、Pydantic 校验、
快照序列化），等价于两个进程间的调用，只是省了网卡。
"""
import httpx
import pytest
from pathlib import Path
from sqlalchemy import select
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.schema import CreateTable

from app.config import settings
from app.domain.models import Tenant, User
from MAPstore.backend.domain.catalog_models import Product, ProductVariant
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem
from app.infra.service_client import (CatalogClient, OrderClient,
                                      PlatformClient)


def test_stock_idempotency_schema_compiles_for_sqlite_and_postgresql():
    from MAPstore.backend.domain.catalog_models import StockAdjustmentIdempotency

    for dialect in (sqlite.dialect(), postgresql.dialect()):
        ddl = str(CreateTable(StockAdjustmentIdempotency.__table__).compile(
            dialect=dialect))
        assert "stock_adjustment_idempotencies" in ddl
        assert "idempotency_key" in ddl and "request_hash" in ddl
        assert "uq_stock_adjustment_idempotency_tenant_key" in ddl


def test_0156_stock_idempotency_migration_runs_on_sqlite(tmp_path, monkeypatch):
    """The Catalog migration is independently runnable on SQLite CI."""
    from alembic import command
    from alembic.config import Config
    from sqlalchemy import create_engine, inspect

    db_path = tmp_path / "catalog-stock-idempotency.db"
    backend_root = Path(__file__).resolve().parents[1]
    cfg = Config(str(backend_root / "alembic.ini"))
    cfg.set_main_option("script_location", str(backend_root / "alembic"))
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("DATABASE_URL",
                       f"sqlite+aiosqlite:///{db_path.as_posix()}")

    # Stamp the preceding revision so this focused test exercises only the
    # new migration rather than unrelated historical SQLite limitations.
    command.stamp(cfg, "0155")
    command.upgrade(cfg, "0156")
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        insp = inspect(engine)
        assert insp.has_table("stock_adjustment_idempotencies")
        names = {index["name"] for index in insp.get_indexes(
            "stock_adjustment_idempotencies")}
        assert {
            "ix_stock_adjustment_idempotencies_tenant_id",
            "ix_stock_adjustment_idempotencies_created_at",
        } <= names
    finally:
        engine.dispose()


@pytest.fixture
def rpc_via_main_app(client, monkeypatch):
    """Route each RPC host to its real owning microservice ASGI app."""
    from app import main
    from MAPstore.services.shop_catalog.main import app as catalog_app
    from MAPstore.services.shop_order.main import app as order_app

    real = httpx.AsyncClient

    class HostTransport(httpx.AsyncBaseTransport):
        apps = {"platform-svc": main.app, "catalog-svc": catalog_app,
                "order-svc": order_app}

        async def handle_async_request(self, request):
            transport = httpx.ASGITransport(app=self.apps[request.url.host])
            return await transport.handle_async_request(request)

    def fake_async_client(**kw):
        kw.pop("transport", None)
        return real(transport=HostTransport(), **kw)

    monkeypatch.setattr("app.infra.service_client.httpx.AsyncClient",
                        fake_async_client)
    monkeypatch.setattr(settings, "PLATFORM_SERVICE_URL", "http://platform-svc")
    monkeypatch.setattr(settings, "CATALOG_SERVICE_URL", "http://catalog-svc")
    monkeypatch.setattr(settings, "ORDER_SERVICE_URL", "http://order-svc")


@pytest.fixture
async def catalog_internal_client(client):
    """Direct test client for Catalog's private router after monolith removal."""
    from MAPstore.services.shop_catalog.main import app as catalog_app
    async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=catalog_app),
            base_url="http://catalog-svc") as rpc:
        yield rpc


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


async def test_internal_endpoints_require_token(client, catalog_internal_client):
    r = await catalog_internal_client.post(
        "/internal/catalog/products-brief", json={"product_ids": ["x"]})
    assert r.status_code in (403, 422)   # 缺头 422 / 错头 403，都进不来
    r = await catalog_internal_client.post(
        "/internal/catalog/products-brief", json={"product_ids": ["x"]},
        headers={"X-Internal-Token": "wrong"})
    assert r.status_code == 403
    r = await client.get("/internal/platform/tenant",
                         headers={"X-Internal-Token": settings.INTERNAL_TOKEN})
    assert r.status_code == 200 and r.json()["tenant_id"]


async def test_remote_catalog_synonym_rpc_is_tenant_scoped(client, db_session,
                                                            rpc_via_main_app):
    """Synonyms cross the Catalog boundary as DTOs, never an ERP session."""
    seed = await _seed(db_session)
    catalog = CatalogClient()
    created = await catalog.upsert_synonym(
        tenant_id=seed["tenant"].id, term="charger", aliases=["充电", "adapter"])
    assert created["term"] == "charger"
    assert created["aliases"] == ["充电", "adapter"]

    rows = await catalog.list_synonyms(seed["tenant"].id)
    assert rows and rows[0]["id"] == created["id"]
    assert await catalog.list_synonyms("other-tenant") == []

    assert await catalog.delete_synonym(
        tenant_id=seed["tenant"].id, synonym_id=created["id"]) == {"ok": True}
    assert await catalog.list_synonyms(seed["tenant"].id) == []


async def test_stock_adjust_is_atomic_and_reversible(client, db_session):
    seed = await _seed(db_session)
    catalog = CatalogClient()
    pid, vid = seed["product"].id, seed["variant"].id

    # 整批扣减：主档 2 + 规格 1
    ok = await catalog.adjust_stock(
        [{"product_id": pid, "variant_id": "", "qty": 2},
         {"product_id": pid, "variant_id": vid, "qty": 1}],
        tenant_id=seed["tenant"].id, db=db_session)
    assert ok
    await db_session.commit()
    assert (await db_session.get(Product, pid)).stock == 5
    assert (await db_session.get(ProductVariant, vid)).stock == 2

    # 任一行不足 → 整批失败，已扣的行随回滚还原
    ok = await catalog.adjust_stock(
        [{"product_id": pid, "variant_id": "", "qty": 1},
         {"product_id": pid, "variant_id": vid, "qty": 99}],
        tenant_id=seed["tenant"].id, db=db_session)
    assert not ok
    await db_session.rollback()
    assert (await db_session.get(Product, pid)).stock == 5

    # 回补（取消/退款补偿路径）
    ok = await catalog.adjust_stock(
        [{"product_id": pid, "variant_id": "", "qty": 2},
         {"product_id": pid, "variant_id": vid, "qty": 1}],
        tenant_id=seed["tenant"].id, release=True, db=db_session)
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

    assert await catalog.adjust_stock(
        line, tenant_id=seed["tenant"].id, idempotency_key="pay-1")
    # 同一幂等键重放：返回成功但不重复扣减
    assert await catalog.adjust_stock(
        line, tenant_id=seed["tenant"].id, idempotency_key="pay-1")
    # 远端在自己的会话里提交，刷新本地身份映射后再断言
    db_session.expire_all()
    assert (await db_session.get(Product, pid)).stock == 5


async def test_stock_adjust_commit_failure_does_not_consume_key(
        client, db_session, monkeypatch):
    """The DB receipt rolls back with stock and can be retried."""
    seed = await _seed(db_session)
    from MAPstore.backend.domain.catalog_models import (
        StockAdjustmentIdempotency)
    from MAPstore.services.shop_catalog.internal_api import (
        StockAdjustIn, stock_adjust)

    req = StockAdjustIn(
        tenant_id=seed["tenant"].id,
        lines=[{"product_id": seed["product"].id, "qty": 2}],
        idempotency_key="commit-failure-retry")
    real_commit = db_session.commit
    failed = True

    async def fail_once():
        nonlocal failed
        if failed:
            failed = False
            raise RuntimeError("simulated catalog commit failure")
        await real_commit()

    monkeypatch.setattr(db_session, "commit", fail_once)
    with pytest.raises(RuntimeError, match="simulated catalog commit failure"):
        await stock_adjust(req, db_session)
    await db_session.refresh(seed["product"])
    assert seed["product"].stock == 7
    assert await db_session.scalar(select(StockAdjustmentIdempotency).where(
        StockAdjustmentIdempotency.idempotency_key == req.idempotency_key
    )) is None

    result = await stock_adjust(req, db_session)
    assert result == {"ok": True}
    await db_session.refresh(seed["product"])
    assert seed["product"].stock == 5
    replay = await stock_adjust(req, db_session)
    assert replay == {"ok": True, "deduplicated": True}
    await db_session.refresh(seed["product"])
    assert seed["product"].stock == 5


async def test_stock_adjust_rejects_cross_tenant_product(client, db_session):
    seed = await _seed(db_session)
    from fastapi import HTTPException
    from MAPstore.services.shop_catalog.internal_api import (
        StockAdjustIn, stock_adjust)

    with pytest.raises(HTTPException) as exc:
        await stock_adjust(StockAdjustIn(
            tenant_id="another-tenant",
            lines=[{"product_id": seed["product"].id, "qty": 1}],
            idempotency_key="cross-tenant"), db_session)
    assert exc.value.status_code == 404
    await db_session.refresh(seed["product"])
    assert seed["product"].stock == 7
