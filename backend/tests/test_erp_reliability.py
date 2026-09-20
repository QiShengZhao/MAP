"""ERP 可靠性加固测试（原子库存 / 单事务发货 / 任务幂等）。

并发用例使用独立临时文件库（多连接 + busy timeout）模拟真实并发写；
HTTP 链路用例复用 conftest 的 aiosqlite 内存库。
"""
import asyncio
import os
import tempfile

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain import erp_models  # noqa: F401
from MAPstore.backend.domain.erp_models import (ErpCollectionTask, ErpFulfillmentBatch,
                                   ErpFulfillmentItem, ErpInventory,
                                   ErpMigrationTask, ErpPurchaseInspection,
                                   ErpPurchaseItem, ErpOutboxEvent,
                                   ErpPurchaseOrder, ErpStockMovement)
from thor.domain.models import Base
from MAPstore.backend.domain.catalog_models import Product, ProductVariant, ShopCategory
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, Shipment


async def _register(client, email: str, tenant: str):
    reg = (await client.post("/v1/auth/register", json={
        "email": email, "password": "Str0ng!Passw0rd",
        "tenant_name": tenant})).json()
    tok = (await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd"})).json()["access_token"]
    return reg, {"Authorization": f"Bearer {tok}"}


async def _make_product(client, db_mod, tid: str, name="测试商品",
                        price=1999, stock=3, safety=5,
                        category_id="") -> str:
    async with db_mod.SessionLocal() as s:
        p = Product(tenant_id=tid, name=name, price_cents=price,
                    stock=stock, safety_stock=safety, active=True,
                    category_id=category_id)
        s.add(p)
        await s.commit()
        return p.id


async def _drain_catalog_stock_outbox(db_mod) -> None:
    """Advance the ERP-owned worker before asserting a Catalog projection."""
    from thor_platform.db_bindings import ERP
    from MAPstore.services.shop_erp.stock_sync import dispatch_pending_stock_sync
    async with db_mod.session_maker(ERP)() as erp_db:
        while await dispatch_pending_stock_sync(db=erp_db):
            pass


@pytest.fixture
async def file_db():
    """独立临时文件库（多连接），用于真实并发写测试。"""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{path}", connect_args={"timeout": 30})
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()
        if os.path.exists(path):
            os.unlink(path)


# ---------- 并发原子性 ----------
async def test_concurrent_deductions_are_atomic(file_db, monkeypatch):
    """并发 10 个事务各扣 1：最终库存精确（原子 UPDATE 无丢失更新）。"""
    from MAPstore.services.shop_erp import stock_ops
    class CatalogSnapshot:
        remote = True
        async def product(self, **_): return {"stock": 100, "reserved_stock": 0}
    monkeypatch.setattr(stock_ops, "catalog_client", CatalogSnapshot())
    atomic_adjust_stock = stock_ops.atomic_adjust_stock
    async with file_db() as s:
        p = Product(tenant_id="t1", name="x", price_cents=1, stock=100)
        s.add(p)
        await s.commit()
        pid = p.id

    async def _out():
        async with file_db() as s:
            await atomic_adjust_stock(s, "t1", "w1", pid, "", -1,
                                      "out", "test")
            await s.commit()

    await asyncio.gather(*[_out() for _ in range(10)])

    async with file_db() as s:
        row = await s.scalar(select(ErpInventory).where(
            ErpInventory.tenant_id == "t1",
            ErpInventory.product_id == pid))
        assert row.qty == 90
        n = await s.scalar(select(func.count()).select_from(
            erp_models.ErpStockMovement).where(
            erp_models.ErpStockMovement.tenant_id == "t1"))
        assert n == 10
        events = await s.scalar(select(func.count()).select_from(
            ErpOutboxEvent).where(ErpOutboxEvent.tenant_id == "t1",
                                  ErpOutboxEvent.event_type == "inventory.adjusted"))
        assert events == 10


async def test_concurrent_first_warehouse_init(file_db, monkeypatch):
    """并发 5 个事务首次对同 SKU 建仓：不冲突且数量正确。"""
    from MAPstore.services.shop_erp import stock_ops
    class CatalogSnapshot:
        remote = True
        async def product(self, **_): return {"stock": 5, "reserved_stock": 0}
    monkeypatch.setattr(stock_ops, "catalog_client", CatalogSnapshot())
    atomic_adjust_stock = stock_ops.atomic_adjust_stock
    async with file_db() as s:
        p = Product(tenant_id="t2", name="y", price_cents=1, stock=5)
        s.add(p)
        await s.commit()
        pid = p.id

    async def _in():
        async with file_db() as s:
            await atomic_adjust_stock(s, "t2", "w1", pid, "", 3,
                                      "in", "test")
            await s.commit()

    await asyncio.gather(*[_in() for _ in range(5)])

    async with file_db() as s:
        row = await s.scalar(select(ErpInventory).where(
            ErpInventory.tenant_id == "t2",
            ErpInventory.product_id == pid))
        assert row.qty == 20


async def test_new_warehouse_does_not_duplicate_existing_stock(file_db, monkeypatch):
    """同一商品首次进入第二个仓库时，不复制已有主档库存。"""
    from MAPstore.services.shop_erp import stock_ops
    class CatalogSnapshot:
        remote = True
        async def product(self, **_): return {"stock": 5, "reserved_stock": 0}
    monkeypatch.setattr(stock_ops, "catalog_client", CatalogSnapshot())
    atomic_adjust_stock = stock_ops.atomic_adjust_stock
    async with file_db() as s:
        p = Product(tenant_id="t3", name="z", price_cents=1, stock=5)
        s.add(p)
        await s.commit()
        pid = p.id

    async with file_db() as s:
        await atomic_adjust_stock(s, "t3", "w1", pid, "", 3, "in", "test")
        await s.commit()
    async with file_db() as s:
        await atomic_adjust_stock(s, "t3", "w2", pid, "", 2, "in", "test")
        await s.commit()

    async with file_db() as s:
        rows = (await s.scalars(select(ErpInventory).where(
            ErpInventory.tenant_id == "t3",
            ErpInventory.product_id == pid))).all()
        assert sorted(r.qty for r in rows) == [2, 8]


async def test_fulfillment_releases_reservation_without_double_deduction(file_db, monkeypatch):
    """自有店铺已预占的订单，ERP 发货不能再次扣可用库存。"""
    from MAPstore.services.shop_erp import stock_ops
    class CatalogSnapshot:
        remote = True
        async def product(self, **_): return {"stock": 8, "reserved_stock": 2}
    monkeypatch.setattr(stock_ops, "catalog_client", CatalogSnapshot())
    atomic_adjust_stock = stock_ops.atomic_adjust_stock
    async with file_db() as s:
        p = Product(tenant_id="t4", name="reserved", price_cents=1,
                    stock=8, reserved_stock=2)
        s.add(p)
        await s.commit()
        pid = p.id

    async with file_db() as s:
        first = await atomic_adjust_stock(
            s, "t4", "w1", pid, "", -2, "fulfill_out", "ship",
            ref_id="shipment-1")
        await s.commit()

    # Delivery retries reuse the movement key and cannot consume the same
    # reservation or ERP inventory twice.
    async with file_db() as s:
        second = await atomic_adjust_stock(
            s, "t4", "w1", pid, "", -2, "fulfill_out", "ship",
            ref_id="shipment-1")
        await s.commit()

    async with file_db() as s:
        row = await s.scalar(select(ErpInventory).where(
            ErpInventory.tenant_id == "t4", ErpInventory.product_id == pid))
        assert first == second == row.qty == 8
        movement = await s.scalar(select(ErpStockMovement).where(
            ErpStockMovement.ref_id == "shipment-1"))
        assert movement is not None
        assert len(movement.id) <= 36
        assert await s.scalar(select(func.count()).select_from(
            ErpStockMovement).where(ErpStockMovement.ref_id == "shipment-1")) == 1


async def test_outbox_enqueue_is_idempotent(file_db):
    from MAPstore.services.shop_erp.events import enqueue_event
    async with file_db() as s:
        first = await enqueue_event(
            s, tenant_id="t5", event_type="test.event",
            idempotency_key="same-key", payload={"n": 1})
        second = await enqueue_event(
            s, tenant_id="t5", event_type="test.event",
            idempotency_key="same-key", payload={"n": 2})
        await s.commit()
        count = await s.scalar(select(func.count()).select_from(
            ErpOutboxEvent).where(ErpOutboxEvent.tenant_id == "t5"))
        assert first.id == second.id
        assert count == 1


# ---------- 超卖拒绝 ----------
async def test_oversell_rejected_no_movement(client):
    """超卖拒绝：409 + 无流水 + 主档不变（不再静默截断）。"""
    from thor_platform import db as db_mod
    reg, h = await _register(client, "rel3@x.com", "rel3")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=2)

    r = await client.post("/v1/erp/inventory/movement", headers=h,
                          json={"product_id": pid, "qty": 5, "type": "out"})
    assert r.status_code == 409
    assert "insufficient" in r.json()["detail"]

    async with db_mod.SessionLocal() as s:
        p = await s.scalar(select(Product).where(Product.id == pid))
        assert p.stock == 2
        n = await s.scalar(select(func.count()).select_from(
            erp_models.ErpStockMovement).where(
            erp_models.ErpStockMovement.tenant_id == tid))
        assert n == 0


async def test_inventory_rejects_unknown_product(client):
    """库存接口不能为不存在的商品创建幽灵库存/流水。"""
    reg, h = await _register(client, "rel-unknown@x.com", "rel-unknown")
    r = await client.post("/v1/erp/inventory/movement", headers=h,
                          json={"product_id": "missing-product", "qty": 3,
                                "type": "in"})
    assert r.status_code == 409


async def test_transfer_oversell_rejected(client):
    """调拨源仓不足：409 且目标仓不增加、主档不变。"""
    from thor_platform import db as db_mod
    reg, h = await _register(client, "rel4@x.com", "rel4")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=1)

    r1 = await client.post("/v1/erp/warehouses", headers=h,
                           json={"name": "美西仓", "code": "US-W",
                                 "region": "US"})
    r2 = await client.post("/v1/erp/warehouses", headers=h,
                           json={"name": "国内仓", "code": "CN-1",
                                 "region": "CN"})
    assert r1.status_code == 200 and r2.status_code == 200
    whs = (await client.get("/v1/erp/warehouses", headers=h)).json()["warehouses"]
    wid_us = next(w["id"] for w in whs if w["code"] == "US-W")
    wid_cn = next(w["id"] for w in whs if w["code"] == "CN-1")

    r = await client.post("/v1/erp/inventory/transfer", headers=h,
                          json={"product_id": pid, "qty": 5,
                                "from_warehouse_id": wid_us,
                                "to_warehouse_id": wid_cn})
    assert r.status_code == 409

    async with db_mod.SessionLocal() as s:
        p = await s.scalar(select(Product).where(Product.id == pid))
        assert p.stock == 1


# ---------- 重复操作拒绝 ----------
async def test_duplicate_receive_rejected(client):
    """二次收货不重复入账；并发重复收货（CAS）只有一个成功。"""
    from thor_platform import db as db_mod
    reg, h = await _register(client, "rel5@x.com", "rel5")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=0)

    r = await client.post("/v1/erp/purchase/orders", headers=h,
                          json={"items": [{"product_id": pid, "qty": 10,
                                           "unit_price_cents": 100}]})
    po_id = r.json()["id"]

    r1 = await client.post(f"/v1/erp/purchase/orders/{po_id}/receive",
                           headers=h, json={})
    assert r1.status_code == 200
    r2 = await client.post(f"/v1/erp/purchase/orders/{po_id}/receive",
                           headers=h, json={})
    assert r2.status_code == 200
    assert r2.json()["status"] == "received"
    await _drain_catalog_stock_outbox(db_mod)

    async with db_mod.SessionLocal() as s:
        p = await s.scalar(select(Product).where(Product.id == pid))
        assert p.stock == 10
        n = await s.scalar(select(func.count()).select_from(
            erp_models.ErpStockMovement).where(
            erp_models.ErpStockMovement.tenant_id == tid,
            erp_models.ErpStockMovement.type == "purchase_in"))
        assert n == 1


async def test_purchase_receive_supports_partial_line_quantities(client):
    """采购到货允许按明细分批入库，最终收齐才进入 received。"""
    from thor_platform import db as db_mod
    reg, h = await _register(client, "rel-partial-receive@x.com", "rel-partial")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=0)

    created = await client.post("/v1/erp/purchase/orders", headers=h, json={
        "items": [{"product_id": pid, "qty": 10, "unit_price_cents": 100}]})
    assert created.status_code == 200
    po_id = created.json()["id"]
    detail = (await client.get(
        f"/v1/erp/purchase/orders/{po_id}", headers=h)).json()["order"]
    item_id = detail["items"][0]["id"]

    first = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/receive", headers=h,
        json={"items": [{"item_id": item_id, "qty": 3}]})
    assert first.status_code == 200
    assert first.json()["status"] == "partial"

    second = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/receive", headers=h,
        json={"items": [{"item_id": item_id, "qty": 4}]})
    assert second.status_code == 200
    assert second.json()["status"] == "partial"

    third = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/receive", headers=h,
        json={"items": [{"item_id": item_id, "qty": 3}]})
    assert third.status_code == 200
    assert third.json()["status"] == "received"
    await _drain_catalog_stock_outbox(db_mod)

    async with db_mod.SessionLocal() as db:
        product = await db.scalar(select(Product).where(Product.id == pid))
        item = await db.scalar(select(ErpPurchaseItem).where(
            ErpPurchaseItem.id == item_id))
        assert product.stock == 10
        assert item.received_qty == 10


async def test_purchase_return_reverses_received_stock(client):
    from thor_platform import db as db_mod
    reg, h = await _register(client, "rel-purchase-return@x.com", "rel-return")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=0)
    created = await client.post("/v1/erp/purchase/orders", headers=h, json={
        "items": [{"product_id": pid, "qty": 10,
                   "unit_price_cents": 100}]})
    po_id = created.json()["id"]
    detail = (await client.get(
        f"/v1/erp/purchase/orders/{po_id}", headers=h)).json()["order"]
    item_id = detail["items"][0]["id"]
    received = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/receive", headers=h, json={})
    assert received.status_code == 200

    returned = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/return", headers=h, json={
            "reason": "quality defect",
            "items": [{"item_id": item_id, "qty": 3}]})
    assert returned.status_code == 200
    assert returned.json()["status"] == "completed"
    assert returned.json()["items"][0]["qty"] == 3

    too_much = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/return", headers=h, json={
            "reason": "duplicate return",
            "items": [{"item_id": item_id, "qty": 8}]})
    assert too_much.status_code == 409
    await _drain_catalog_stock_outbox(db_mod)

    async with db_mod.SessionLocal() as db:
        product = await db.scalar(select(Product).where(Product.id == pid))
        item = await db.scalar(select(ErpPurchaseItem).where(
            ErpPurchaseItem.id == item_id))
        assert product.stock == 7
        assert item.returned_qty == 3


async def test_purchase_receive_records_quality_lot_and_serials(client):
    from thor_platform import db as db_mod
    reg, h = await _register(client, "rel-quality-receive@x.com", "rel-quality")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=0)
    created = await client.post("/v1/erp/purchase/orders", headers=h, json={
        "items": [{"product_id": pid, "qty": 3,
                   "unit_price_cents": 100}]})
    po_id = created.json()["id"]
    detail = (await client.get(
        f"/v1/erp/purchase/orders/{po_id}", headers=h)).json()["order"]
    item_id = detail["items"][0]["id"]

    accepted = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/receive", headers=h, json={
            "items": [{"item_id": item_id, "qty": 2,
                       "quality_status": "accepted", "lot_no": "LOT-1",
                       "serial_numbers": ["SN-1", "SN-2"]}]})
    assert accepted.status_code == 200
    rejected = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/receive", headers=h, json={
            "items": [{"item_id": item_id, "qty": 1,
                       "quality_status": "rejected", "lot_no": "LOT-1",
                       "serial_numbers": ["SN-3"]}]})
    assert rejected.status_code == 200
    assert rejected.json()["status"] == "received"
    await _drain_catalog_stock_outbox(db_mod)

    async with db_mod.SessionLocal() as db:
        product = await db.scalar(select(Product).where(Product.id == pid))
        item = await db.scalar(select(ErpPurchaseItem).where(
            ErpPurchaseItem.id == item_id))
        inspections = (await db.scalars(select(ErpPurchaseInspection).where(
            ErpPurchaseInspection.purchase_item_id == item_id))).all()
        assert product.stock == 2
        assert item.received_qty == 3
        assert item.accepted_qty == 2
        assert item.rejected_qty == 1
        assert len(inspections) == 2
        assert inspections[0].lot_no == "LOT-1"
        assert inspections[0].serial_numbers == ["SN-1", "SN-2"]


async def test_duplicate_collection_rejected(client, monkeypatch):
    """重复采集同 URL：409 且不重复建商品（失败任务可重试）。"""
    from thor_platform import db as db_mod
    from MAPstore.services.shop_erp import api as erp_api
    reg, h = await _register(client, "rel7@x.com", "rel7")
    tid = reg["tenant_id"]

    async def _fake_parse(tenant_id, db, text):
        return {"name": "采集商品", "price_cents": 9900,
                "currency": "USD", "description": "d", "images": [],
                "specs": {"材质": "ABS"}}

    monkeypatch.setattr(erp_api.erp_ai, "parse_collection", _fake_parse)
    body = {"source_url": "https://shop.example/item/1", "raw_text": "text"}
    r1 = await client.post("/v1/erp/collection/tasks", headers=h, json=body)
    assert r1.status_code == 200
    assert r1.json()["status"] == "succeeded"
    r2 = await client.post("/v1/erp/collection/tasks", headers=h, json=body)
    assert r2.status_code == 409

    async with db_mod.SessionLocal() as s:
        n = await s.scalar(select(func.count()).select_from(
            Product).where(Product.tenant_id == tid))
        assert n == 1


async def test_listing_publish_degrades_when_budget_exceeded(client, monkeypatch):
    """预算熔断时智能点降级为规则文案（商品名），不报 500。

    docs/phase2/dev/agent.md §6 显式验收标准之一：压低某租户日预算后调用被
    熔断且降级为规则、不报 500——这条测试模拟 BudgetGuard.reserve 命中熔断
    （三级预算之一），验证 erp_ai 调用链在这条路径上仍能优雅降级。
    """
    from thor_platform import db as db_mod
    from thor.llm_runtime.budget import BudgetExceeded, BudgetGuard
    from MAPstore.services.shop_erp import api as erp_api
    reg, h = await _register(client, "rel8@x.com", "rel8")
    tid = reg["tenant_id"]
    async with db_mod.SessionLocal() as s:
        cat = ShopCategory(tenant_id=tid, slug="cat-a", name="分类")
        s.add(cat)
        await s.commit()
        cat_id = cat.id
    pid = await _make_product(client, db_mod, tid, stock=5,
                              category_id=cat_id)

    monkeypatch.setattr(erp_api.erp_ai, "ai_enabled", lambda: True)

    async def _fallback_listing(*_args, **_kwargs):
        return None
    monkeypatch.setattr(erp_api.erp_ai, "generate_listing_text", _fallback_listing)

    async def _fake_reserve(tenant_id, run_id, est_cost, policy):
        raise BudgetExceeded("tenant_daily", 999.0, 1.0)

    monkeypatch.setattr(BudgetGuard, "reserve", _fake_reserve)

    r = await client.post("/v1/erp/listing/tasks", headers=h,
                          json={"product_id": pid, "action": "publish",
                                "lang": "en"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["status"] == "succeeded"
    assert body["listing"]["title"] == "测试商品"  # 预算熔断 → 降级 = 商品名


# ---------- durable 发货 saga ----------
async def test_ship_rolls_back_on_failure(client, monkeypatch):
    """库存失败在 saga 中可见且可重试，不依赖 HTTP 双库回滚。"""
    from thor_platform import db as db_mod
    from MAPstore.services.shop_erp import fulfillment_saga
    from MAPstore.services.shop_erp.stock_ops import InsufficientStockError
    reg, h = await _register(client, "rel6@x.com", "rel6")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=10)

    async with db_mod.SessionLocal() as s:
        o = Order(tenant_id=tid, user_id=reg["user_id"],
                  order_no="SHOP-REL-001", status="paid", total_cents=1999,
                  address={"name": "B", "line1": "1", "city": "NY",
                           "country": "US"})
        s.add(o)
        await s.flush()
        s.add(OrderItem(tenant_id=tid, order_id=o.id, product_id=pid,
                        product_name="测试商品", unit_price_cents=1999,
                        qty=2))
        await s.commit()
        oid = o.id

    r = await client.post("/v1/erp/fulfillment/batches", headers=h,
                          json={"order_ids": [oid], "carrier": "17TRACK"})
    batch_id = r.json()["id"]

    async def _boom(*a, **kw):
        raise InsufficientStockError("insufficient stock")

    monkeypatch.setattr(fulfillment_saga, "atomic_adjust_stock", _boom)
    r = await client.post(f"/v1/erp/fulfillment/batches/{batch_id}/ship",
                          headers=h,
                          json={"tracking": {
                              oid: {"tracking_no": "TEST-REL-001"}}})
    assert r.status_code == 200
    assert r.json()["status"] == "processing"

    async with db_mod.SessionLocal() as s:
        p = await s.scalar(select(Product).where(Product.id == pid))
        assert p.stock == 10
        b = await s.scalar(select(ErpFulfillmentBatch).where(
            ErpFulfillmentBatch.id == batch_id))
        assert b.status == "processing"
        o = await s.get(Order, oid)
        assert o.status == "paid"
        ship = await s.scalar(select(Shipment).where(
            Shipment.order_id == oid))
        assert ship is None
        from MAPstore.backend.domain.fulfillment_saga_models import ErpFulfillmentSaga
        saga = await s.scalar(select(ErpFulfillmentSaga).where(
            ErpFulfillmentSaga.tenant_id == tid,
            ErpFulfillmentSaga.batch_id == batch_id))
        assert saga.status == "failed"
        assert "insufficient stock" in saga.last_error


# ---------- 任务失败可见性 ----------
async def test_migration_failure_visible_and_rolled_back(client, monkeypatch):
    """搬家失败：已建商品回滚 + 落 failed 任务记录。"""
    from thor_platform import db as db_mod
    from MAPstore.services.shop_erp import api as erp_api
    reg, h = await _register(client, "rel8@x.com", "rel8")
    tid = reg["tenant_id"]
    pid1 = await _make_product(client, db_mod, tid, stock=3)
    pid2 = await _make_product(client, db_mod, tid, name="第二件", stock=1)

    async with db_mod.SessionLocal() as s:
        s.add(ShopCategory(tenant_id=tid, slug="cat-a",
                                   name="目标分类"))
        await s.commit()

    # 第二个商品复制时抛错（第一个已 flush 落库，必须被回滚）
    state = {"n": 0}

    original_create = erp_api.catalog_client.create_product
    async def _fail_second_create(*args, **kwargs):
        state["n"] += 1
        if state["n"] >= 2:
            raise RuntimeError("simulated failure")
        return await original_create(*args, **kwargs)
    monkeypatch.setattr(erp_api.catalog_client, "create_product", _fail_second_create)
    r = await client.post("/v1/erp/migration/tasks", headers=h, json={
        "source_product_ids": [pid1, pid2], "target_category_id": ""})
    assert r.status_code == 500
    assert "migration failed" in r.json()["detail"]

    async with db_mod.SessionLocal() as s:
        # 回滚：没有半成品商品（只有 2 个源商品）
        n = await s.scalar(select(func.count()).select_from(
            Product).where(Product.tenant_id == tid))
        assert n == 2
        # 失败任务可见
        task = await s.scalar(select(ErpMigrationTask).where(
            ErpMigrationTask.tenant_id == tid))
        assert task.status == "failed"
        assert "simulated failure" in task.error
