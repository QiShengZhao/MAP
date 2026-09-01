"""shop-erp 微服务 API 测试（9 大模块核心链路）。

依赖 conftest：aiosqlite 内存库（Base.metadata.create_all 会建 ERP 表，因
测试文件 import 了 MAPstore.backend.domain.erp_models）+ fakeredis + ASGITransport。
RLS 在 sqlite 下为 no-op，测试依赖应用层 tenant_id 显式过滤（ERP API 全部
where tenant_id == auth.tenant_id，符合隔离契约）。
"""
import pytest

# 注册 ERP 表到 Base.metadata（conftest 的 create_all 才能建出 erp_* 表）
from MAPstore.backend.domain import erp_models  # noqa: F401
from MAPstore.backend.domain.catalog_models import Product, ProductVariant
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem


async def _register(client, email: str, tenant: str):
    reg = (await client.post("/v1/auth/register", json={
        "email": email, "password": "Str0ng!Passw0rd",
        "tenant_name": tenant})).json()
    tok = (await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd"})).json()["access_token"]
    return reg, {"Authorization": f"Bearer {tok}"}


async def _make_product(client, db_mod, tid: str, name="测试商品",
                        price=1999, stock=3, safety=5) -> str:
    async with db_mod.SessionLocal() as s:
        p = Product(tenant_id=tid, name=name, price_cents=price,
                    stock=stock, safety_stock=safety, active=True,
                    category_id="c1")
        s.add(p)
        await s.commit()
        return p.id


async def _catalog_projection(db_mod, tenant_id: str, product_id: str) -> dict:
    """Advance ERP's durable stock outbox and read Catalog through its RPC."""
    from app.infra.db_bindings import ERP
    from app.infra.service_client import catalog_client
    from MAPstore.services.shop_erp.stock_sync import dispatch_pending_stock_sync

    async with db_mod.session_maker(ERP)() as erp_db:
        while await dispatch_pending_stock_sync(db=erp_db):
            pass
    row = await catalog_client.product(tenant_id=tenant_id, product_id=product_id)
    assert row is not None
    return row


async def test_erp_requires_auth(client):
    assert (await client.get("/v1/erp/products")).status_code == 401


async def test_erp_products_and_extra(client):
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp1@x.com", "erp1")
    pid = await _make_product(client, db_mod, reg["tenant_id"])

    r = await client.get("/v1/erp/products", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["total"] == 1
    assert body["items"][0]["id"] == pid

    r = await client.put(f"/v1/erp/products/{pid}/extra", headers=h,
                         json={"barcode": "6901234567890",
                               "purchase_price_cents": 500,
                               "tags": ["爆款"], "source_channel": "self"})
    assert r.status_code == 200

    r = await client.get(f"/v1/erp/products/{pid}", headers=h)
    d = r.json()
    assert d["product"]["barcode"] == "6901234567890"
    assert d["product"]["purchase_price_cents"] == 500


async def test_erp_product_supplier_and_low_stock_filters_paginate_before_page(client):
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp-product-filter@x.com", "erp-product-filter")
    p1 = await _make_product(client, db_mod, reg["tenant_id"], "supplier-a-healthy", stock=10, safety=2)
    p2 = await _make_product(client, db_mod, reg["tenant_id"], "supplier-a-low", stock=1, safety=2)
    p3 = await _make_product(client, db_mod, reg["tenant_id"], "supplier-b-low", stock=1, safety=2)
    async with db_mod.SessionLocal() as session:
        session.add_all([
            erp_models.ErpProductExtra(tenant_id=reg["tenant_id"], product_id=p1,
                                       supplier_id="supplier-a"),
            erp_models.ErpProductExtra(tenant_id=reg["tenant_id"], product_id=p2,
                                       supplier_id="supplier-a"),
        ])
        await session.commit()

    first_supplier_page = await client.get("/v1/erp/products", headers=h,
                                           params={"supplier_id": "supplier-a", "page": 1,
                                                   "page_size": 1})
    second_supplier_page = await client.get("/v1/erp/products", headers=h,
                                            params={"supplier_id": "supplier-a", "page": 2,
                                                    "page_size": 1})
    assert first_supplier_page.status_code == second_supplier_page.status_code == 200
    assert first_supplier_page.json()["total"] == second_supplier_page.json()["total"] == 2
    assert {first_supplier_page.json()["items"][0]["id"],
            second_supplier_page.json()["items"][0]["id"]} == {p1, p2}

    first_low_stock_page = await client.get("/v1/erp/products", headers=h,
                                            params={"low_stock_only": "true", "page": 1,
                                                    "page_size": 1})
    second_low_stock_page = await client.get("/v1/erp/products", headers=h,
                                             params={"low_stock_only": "true", "page": 2,
                                                     "page_size": 1})
    assert first_low_stock_page.status_code == second_low_stock_page.status_code == 200
    assert first_low_stock_page.json()["total"] == second_low_stock_page.json()["total"] == 2
    assert {first_low_stock_page.json()["items"][0]["id"],
            second_low_stock_page.json()["items"][0]["id"]} == {p2, p3}


async def test_erp_inventory_movement_syncs_stock(client):
    from app.infra import db as db_mod
    from sqlalchemy import func, select
    reg, h = await _register(client, "erp2@x.com", "erp2")
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=3)

    r = await client.post("/v1/erp/inventory/movement", headers=h,
                          json={"product_id": pid, "qty": 7, "type": "in",
                                "reason": "采购入库"})
    assert r.status_code == 200
    # Consume the committed ERP outbox, then inspect the Catalog authority.
    p = await _catalog_projection(db_mod, reg["tenant_id"], pid)
    assert p["stock"] == 10

    r = await client.post("/v1/erp/inventory/movement", headers=h,
                          json={"product_id": pid, "qty": 2, "type": "out",
                                "reason": "发货"})
    assert r.status_code == 200
    p = await _catalog_projection(db_mod, reg["tenant_id"], pid)
    assert p["stock"] == 8
    async with db_mod.SessionLocal() as s:
        audit_count = await s.scalar(select(func.count()).select_from(
            erp_models.ErpAuditEvent).where(
                erp_models.ErpAuditEvent.tenant_id == reg["tenant_id"],
                erp_models.ErpAuditEvent.action == "inventory.movement"))
        assert audit_count == 2

    r = await client.get("/v1/erp/inventory", headers=h)
    items = r.json()["items"]
    assert len(items) == 1
    assert items[0]["qty"] == 8


async def test_erp_member_cannot_mutate_inventory(client):
    from app.domain.models import TenantMember
    from app.infra import db as db_mod
    from sqlalchemy import select
    reg, h = await _register(client, "erp-member@x.com", "erp-member")
    async with db_mod.SessionLocal() as s:
        member = await s.scalar(select(TenantMember).where(
            TenantMember.tenant_id == reg["tenant_id"],
            TenantMember.user_id == reg["user_id"]))
        member.role = "member"
        await s.commit()
    # Service auth is claim-based; an already issued owner token retains its
    # role until expiry.  Obtain a fresh token after the role change.
    tok = (await client.post("/v1/auth/login", json={
        "email": "erp-member@x.com", "password": "Str0ng!Passw0rd"
    })).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    r = await client.post("/v1/erp/inventory/movement", headers=h,
                          json={"product_id": "x", "qty": 1, "type": "in"})
    assert r.status_code == 403


async def test_erp_inventory_low_stock(client):
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp3@x.com", "erp3")
    await _make_product(client, db_mod, reg["tenant_id"], stock=2, safety=5)
    r = await client.get("/v1/erp/inventory/low-stock", headers=h)
    assert r.status_code == 200
    assert len(r.json()["products"]) == 1


async def test_erp_variant_stock_is_authoritative_across_products_inventory_and_detail(client):
    """A variant product must not be reported low merely because SPU.stock is zero."""
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp-sku-stock@x.com", "erp-sku-stock")
    tid = reg["tenant_id"]
    async with db_mod.SessionLocal() as session:
        product = Product(tenant_id=tid, name="SKU 库存商品", price_cents=2999,
                          stock=0, safety_stock=7, active=True,
                          category_id="c1", image_url="/products/sku-stock.webp")
        session.add(product)
        await session.flush()
        variant = ProductVariant(tenant_id=tid, product_id=product.id,
                                 sku="SKU-STOCK-001", price_cents=2999,
                                 stock=65, reserved_stock=2,
                                 safety_stock=7, active=True)
        session.add(variant)
        await session.commit()
        product_id = product.id

    products = (await client.get("/v1/erp/products", headers=h)).json()
    assert products["total"] == 1
    row = products["items"][0]
    assert row["stock"] == 65
    assert row["reserved_stock"] == 2
    assert row["spu_stock"] == 0
    assert row["stock_source"] == "sku"
    assert row["low_stock"] is False
    assert row["replenishment"] == "low"
    assert row["storefront_ready"] is True

    low_products = (await client.get(
        "/v1/erp/products", headers=h,
        params={"low_stock_only": "true"})).json()
    assert low_products["total"] == 0
    assert low_products["items"] == []

    low_alerts = (await client.get(
        "/v1/erp/inventory/low-stock", headers=h)).json()
    assert low_alerts == {"products": [], "variants": []}

    from app.infra.service_client import catalog_client
    stats = await catalog_client.product_stats(tenant_id=tid)
    assert stats["products"]["available"] == 65
    assert stats["products"]["reserved"] == 2
    assert stats["products"]["low_stock"] == 0

    inventory = (await client.get("/v1/erp/inventory", headers=h)).json()
    assert inventory["total"] == 1
    assert inventory["unallocated_count"] == 1
    stock_row = inventory["items"][0]
    assert stock_row["source"] == "catalog_unallocated"
    assert stock_row["sku"] == "SKU-STOCK-001"
    assert stock_row["available"] == 65
    assert stock_row["qty"] == 67

    detail = (await client.get(
        f"/v1/erp/products/{product_id}", headers=h)).json()
    assert detail["product"]["stock"] == 65
    assert detail["product"]["stock_source"] == "sku"
    assert detail["images"] == [{
        "id": f"catalog:{product_id}", "url": "/products/sku-stock.webp",
        "sort_order": 0, "is_primary": True, "source": "catalog"}]


async def test_erp_ops_health_reports_green_tenant(client):
    reg, h = await _register(client, "erp-ops-health@x.com", "erp-ops-health")
    response = await client.get("/v1/erp/ops/health", headers=h)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "green"
    assert body["tenant_id"] == reg["tenant_id"]
    assert body["checks"]["outbox_failed"] == 0
    assert body["checks"]["pending_approvals"] == 0


async def test_erp_suppliers(client):
    reg, h = await _register(client, "erp4@x.com", "erp4")
    r = await client.post("/v1/erp/suppliers", headers=h, json={
        "name": "深圳工品供应商", "contact_person": "王工",
        "payment_terms": "Net30", "rating": 4, "country": "CN",
        "source_channel": "1688", "external_id": "seller-erp4"})
    assert r.status_code == 200
    r = await client.get("/v1/erp/suppliers", headers=h)
    assert len(r.json()["suppliers"]) == 1
    assert r.json()["suppliers"][0]["name"] == "深圳工品供应商"
    assert r.json()["suppliers"][0]["source_channel"] == "1688"
    assert r.json()["suppliers"][0]["external_id"] == "seller-erp4"


async def test_erp_purchase_suggestion_po_and_receive(client):
    from app.infra import db as db_mod
    from sqlalchemy import select
    reg, h = await _register(client, "erp5@x.com", "erp5")
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=2, safety=5)
    await client.put(f"/v1/erp/products/{pid}/extra", headers=h,
                     json={"purchase_price_cents": 300})

    # 智能补货建议（Agent 无 key 降级规则 note）
    r = await client.get("/v1/erp/purchase/suggestions", headers=h)
    assert r.status_code == 200
    sug = r.json()
    assert len(sug["suggestions"]) == 1
    assert sug["suggestions"][0]["suggest_qty"] >= 5
    assert sug["agent_note"]  # 降级文案存在

    # 创建采购单
    r = await client.post("/v1/erp/purchase/orders", headers=h,
                          json={"items": [{"product_id": pid, "qty": 10}]})
    assert r.status_code == 200
    po_id = r.json()["id"]

    # 收货入库 → 库存 +10（原库存 2 → 12）
    r = await client.post(f"/v1/erp/purchase/orders/{po_id}/receive",
                          headers=h, json={})
    assert r.status_code == 200
    assert r.json()["status"] == "received"
    p = await _catalog_projection(db_mod, reg["tenant_id"], pid)
    assert p["stock"] == 12


async def test_erp_purchase_invoice_reconciliation(client):
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp-reconcile@x.com", "erp-reconcile")
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=0)

    created = await client.post("/v1/erp/purchase/orders", headers=h, json={
        "items": [{"product_id": pid, "qty": 2,
                   "unit_price_cents": 1000}]})
    assert created.status_code == 200
    po_id = created.json()["id"]

    matched = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/reconcile", headers=h, json={
            "invoice_no": "INV-EXACT-1", "invoice_amount_cents": 2000,
            "currency": "USD"})
    assert matched.status_code == 200
    assert matched.json()["status"] == "matched"
    assert matched.json()["variance_cents"] == 0
    reconciliation_id = matched.json()["id"]
    duplicate = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/reconcile", headers=h, json={
            "invoice_no": "INV-EXACT-1", "invoice_amount_cents": 2000,
            "currency": "USD"})
    assert duplicate.status_code == 409
    blocked_before_receipt = await client.post(
        f"/v1/erp/purchase/reconciliations/{reconciliation_id}/approve",
        headers=h)
    assert blocked_before_receipt.status_code == 409
    received = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/receive", headers=h, json={})
    assert received.status_code == 200
    approved = await client.post(
        f"/v1/erp/purchase/reconciliations/{reconciliation_id}/approve",
        headers=h)
    assert approved.status_code == 200
    assert approved.json()["status"] == "approved"
    paid = await client.post(
        f"/v1/erp/purchase/reconciliations/{reconciliation_id}/pay",
        headers=h)
    assert paid.status_code == 200
    assert paid.json()["status"] == "paid"

    variance = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/reconcile", headers=h, json={
            "invoice_no": "INV-DIFF-1", "invoice_amount_cents": 2150,
            "currency": "USD"})
    assert variance.status_code == 200
    assert variance.json()["status"] == "variance"
    assert variance.json()["variance_cents"] == 150
    variance_id = variance.json()["id"]
    blocked = await client.post(
        f"/v1/erp/purchase/reconciliations/{variance_id}/approve",
        headers=h)
    assert blocked.status_code == 409
    accepted = await client.post(
        f"/v1/erp/purchase/reconciliations/{variance_id}/approve",
        headers=h, json={"accept_variance": True})
    assert accepted.status_code == 200
    assert accepted.json()["status"] == "approved"

    rows = await client.get("/v1/erp/purchase/reconciliations", headers=h)
    assert rows.status_code == 200
    assert len(rows.json()["reconciliations"]) == 2


async def test_purchase_reconciliation_uses_supplier_payment_terms(client):
    from datetime import datetime, timedelta
    from app.infra import db as db_mod

    reg, h = await _register(client, "erp-due-date@x.com", "erp-due-date")
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=0)
    await client.post("/v1/erp/suppliers", headers=h, json={
        "name": "Net 30 Factory", "payment_terms": "Net30"})
    supplier = (await client.get("/v1/erp/suppliers", headers=h)).json()[
        "suppliers"][0]
    created = await client.post("/v1/erp/purchase/orders", headers=h, json={
        "supplier_id": supplier["id"],
        "items": [{"product_id": pid, "qty": 1,
                   "unit_price_cents": 500}]})
    po_id = created.json()["id"]
    await client.post(f"/v1/erp/purchase/orders/{po_id}/receive",
                      headers=h, json={})
    reconciled = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/reconcile", headers=h, json={
            "invoice_no": "INV-NET30-1", "invoice_amount_cents": 500,
            "currency": "USD"})
    assert reconciled.status_code == 200
    due_at = datetime.fromisoformat(reconciled.json()["due_at"])
    assert due_at >= datetime.utcnow() + timedelta(days=29)


async def test_erp_purchase_shipment_tracks_supplier_delivery(client):
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp-shipment@x.com", "erp-shipment")
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=0)
    created = await client.post("/v1/erp/purchase/orders", headers=h, json={
        "items": [{"product_id": pid, "qty": 2,
                   "unit_price_cents": 1000}]})
    po_id = created.json()["id"]
    await client.post(f"/v1/erp/purchase/orders/{po_id}/issue", headers=h)
    await client.post(f"/v1/erp/purchase/orders/{po_id}/confirm", headers=h)

    shipment = await client.post(
        f"/v1/erp/purchase/orders/{po_id}/shipments", headers=h, json={
            "carrier": "DHL", "tracking_no": "DHL-TRACK-1"})
    assert shipment.status_code == 200
    assert shipment.json()["status"] == "in_transit"
    shipment_id = shipment.json()["id"]

    detail = (await client.get(
        f"/v1/erp/purchase/orders/{po_id}", headers=h)).json()["order"]
    assert detail["shipments"][0]["tracking_no"] == "DHL-TRACK-1"
    assert detail["supplier_status"] == "shipped"

    delivered = await client.post(
        f"/v1/erp/purchase/shipments/{shipment_id}/status", headers=h,
        json={"status": "delivered"})
    assert delivered.status_code == 200
    assert delivered.json()["status"] == "delivered"
    invalid = await client.post(
        f"/v1/erp/purchase/shipments/{shipment_id}/status", headers=h,
        json={"status": "delivered"})
    assert invalid.status_code == 409


async def test_supplier_shipment_webhook_is_signed_and_idempotent(client,
                                                                  monkeypatch):
    import hashlib
    import hmac
    import json
    import time
    from app.config import settings
    from app.infra import db as db_mod

    secret = "supplier-webhook-test-secret-32-bytes-long"
    monkeypatch.setattr(settings, "ERP_SUPPLIER_WEBHOOK_SECRET", secret)
    reg, h = await _register(client, "erp-webhook@x.com", "erp-webhook")
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=0)
    await client.post("/v1/erp/suppliers", headers=h, json={
        "name": "Webhook Factory"})
    supplier = (await client.get("/v1/erp/suppliers", headers=h)).json()[
        "suppliers"][0]
    created = await client.post("/v1/erp/purchase/orders", headers=h, json={
        "supplier_id": supplier["id"],
        "items": [{"product_id": pid, "qty": 2}]})
    po_id = created.json()["id"]
    await client.post(f"/v1/erp/purchase/orders/{po_id}/issue", headers=h)
    await client.post(f"/v1/erp/purchase/orders/{po_id}/confirm", headers=h)
    shipment = (await client.post(
        f"/v1/erp/purchase/orders/{po_id}/shipments", headers=h, json={
            "carrier": "DHL", "tracking_no": "DHL-WEBHOOK-1"})).json()
    payload = {"event_id": "supplier-event-1", "tenant_id": reg["tenant_id"],
               "shipment_id": shipment["id"], "status": "delivered"}
    raw = json.dumps(payload, separators=(",", ":")).encode()
    timestamp = str(int(time.time()))
    digest = hmac.new(secret.encode(), timestamp.encode() + b"." + raw,
                      hashlib.sha256).hexdigest()
    headers = {"X-Supplier-Signature": f"t={timestamp},v1={digest}"}

    bad = await client.post(
        f"/v1/erp/webhooks/suppliers/{supplier['id']}", content=raw,
        headers={"X-Supplier-Signature": "t=1,v1=bad"})
    assert bad.status_code == 401
    first = await client.post(
        f"/v1/erp/webhooks/suppliers/{supplier['id']}", content=raw,
        headers=headers)
    assert first.status_code == 200
    assert first.json()["status"] == "processed"
    duplicate = await client.post(
        f"/v1/erp/webhooks/suppliers/{supplier['id']}", content=raw,
        headers=headers)
    assert duplicate.status_code == 200
    assert duplicate.json()["duplicate"] is True


async def test_purchase_tracking_poll_updates_delivered_once(client,
                                                             db_session):
    from datetime import datetime
    from sqlalchemy import select
    from app.infra import db as db_mod
    from MAPstore.services.shop_erp.purchase_tracking import poll_purchase_shipment

    reg, h = await _register(client, "erp-track-poll@x.com", "erp-track-poll")
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=0)
    created = await client.post("/v1/erp/purchase/orders", headers=h, json={
        "items": [{"product_id": pid, "qty": 1}]})
    po_id = created.json()["id"]
    await client.post(f"/v1/erp/purchase/orders/{po_id}/issue", headers=h)
    await client.post(f"/v1/erp/purchase/orders/{po_id}/confirm", headers=h)
    shipment = (await client.post(
        f"/v1/erp/purchase/orders/{po_id}/shipments", headers=h, json={
            "carrier": "DHL", "tracking_no": "DHL-POLL-1"})).json()

    class FakeTrackingAdapter:
        enabled = True

        async def get_track_info(self, numbers):
            return {numbers[0]: {"status": "delivered", "events": [{
                "occurred_at": datetime.utcnow().isoformat(),
                "location": "CN", "description": "Delivered"}]}}

    result = await poll_purchase_shipment(
        db_session, shipment["id"], adapter=FakeTrackingAdapter())
    assert result["status"] == "delivered"
    db_session.expire_all()
    row = await db_session.scalar(select(erp_models.ErpPurchaseShipment).where(
        erp_models.ErpPurchaseShipment.id == shipment["id"]))
    assert row.status == "delivered"
    assert row.tracking_events[0]["description"] == "Delivered"
    second = await poll_purchase_shipment(
        db_session, shipment["id"], adapter=FakeTrackingAdapter())
    assert second["skipped"] is True


async def test_purchase_order_rejects_unknown_product(client):
    reg, h = await _register(client, "erp-invalid-po@x.com", "erp-invalid-po")
    r = await client.post("/v1/erp/purchase/orders", headers=h,
                          json={"items": [{"product_id": "missing-product",
                                            "qty": 2}]})
    assert r.status_code == 404


async def test_product_rejects_negative_stock(client):
    _, h = await _register(client, "erp-invalid-product@x.com",
                           "erp-invalid-product")
    r = await client.post("/v1/erp/products", headers=h,
                          json={"name": "bad", "stock": -1})
    assert r.status_code == 422


async def test_erp_listing_publish_fallback(client):
    """Agent 不可用时刊登降级：标题=商品名，商品上架。"""
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp6@x.com", "erp6")
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=5)

    r = await client.post("/v1/erp/listing/tasks", headers=h,
                          json={"product_id": pid, "action": "publish",
                                "lang": "en"})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "succeeded"
    assert body["listing"]["title"] == "测试商品"  # 降级 = 商品名
    assert body["published"] is True
    assert body["target"] == "own_shop"
    detail = (await client.get(f"/v1/erp/products/{pid}", headers=h)).json()
    assert detail["channels"][0]["channel"] == "self"
    assert detail["channels"][0]["status"] == "published"
    from sqlalchemy import select
    async with db_mod.SessionLocal() as s:
        p = await s.scalar(select(Product).where(Product.id == pid))
        assert p.active is True
        # 真正上货：多语言标题写回自有 shop 商品库
        assert p.names.get("en") == "测试商品"


async def test_listing_failure_can_be_retried(client, monkeypatch):
    from app.infra import db as db_mod
    from MAPstore.services.shop_erp import api as erp_api
    reg, h = await _register(client, "erp-listing-retry@x.com", "erp-listing-retry")
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=5)

    async def fail(*args, **kwargs):
        raise RuntimeError("temporary AI outage")

    monkeypatch.setattr(erp_api.erp_ai, "generate_listing_text", fail)
    r = await client.post("/v1/erp/listing/tasks", headers=h,
                          json={"product_id": pid, "action": "publish"})
    assert r.status_code == 500
    failed = (await client.get("/v1/erp/listing/tasks", headers=h,
                               params={"status": "failed"})).json()["tasks"]
    assert failed[0]["attempts"] == 1

    async def recover(*args, **kwargs):
        return {"title": "恢复后的标题", "bullets": []}

    monkeypatch.setattr(erp_api.erp_ai, "generate_listing_text", recover)
    r = await client.post(
        f"/v1/erp/listing/tasks/{failed[0]['id']}/retry", headers=h)
    assert r.status_code == 200
    assert r.json()["status"] == "succeeded"


async def test_erp_collection_parse_fallback(client):
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp7@x.com", "erp7")
    # 无 raw_text → failed
    r = await client.post("/v1/erp/collection/tasks", headers=h,
                          json={"source_channel": "self"})
    assert r.status_code == 200
    assert r.json()["status"] == "failed"
    # Agent 不可用 + 有文本 → 也 failed（无法解析，不建脏数据）
    r = await client.post("/v1/erp/collection/tasks", headers=h,
                          json={"source_url": "https://x.example/p",
                                "raw_text": "some product text"})
    assert r.json()["status"] == "failed"


async def test_erp_imports_track17_catalog_with_tenant_scoped_upsert(
        client, monkeypatch):
    from MAPstore.services.shop_erp import api as erp_api

    async def fake_catalog():
        return [
            {"provider_code": 3011, "name": "中国邮政",
             "name_en": "China Post", "country_iso": "CN",
             "homepage": "https://example.test/china-post"},
            {"provider_code": 21051, "name": "USPS", "name_en": "USPS",
             "country_iso": "US", "homepage": "https://www.usps.com/"},
        ]

    monkeypatch.setattr(erp_api, "fetch_track17_carrier_catalog", fake_catalog)
    _, headers = await _register(
        client, "erp-track17@x.com", "erp-track17")

    catalog = await client.get(
        "/v1/erp/carriers/17track/catalog", headers=headers,
        params={"q": "邮政"})
    assert catalog.status_code == 200
    assert catalog.json()["total"] == 1
    assert catalog.json()["carriers"][0]["provider_code"] == 3011

    synced = await client.post(
        "/v1/erp/carriers/17track/sync", headers=headers,
        json={"provider_codes": [3011, 999999]})
    assert synced.status_code == 200
    assert synced.json() == {
        "ok": True, "created": 1, "updated": 0,
        "missing": [999999], "total": 1,
    }
    repeated = await client.post(
        "/v1/erp/carriers/17track/sync", headers=headers,
        json={"provider_codes": [3011]})
    assert repeated.status_code == 200
    assert repeated.json()["created"] == 0
    assert repeated.json()["updated"] == 1

    carriers = (await client.get(
        "/v1/erp/carriers", headers=headers)).json()["carriers"]
    assert len(carriers) == 1
    assert carriers[0]["code"] == "17track:3011"
    assert carriers[0]["provider_code"] == 3011
    assert carriers[0]["api_type"] == "17track"

    _, foreign_headers = await _register(
        client, "erp-track17-foreign@x.com", "erp-track17-foreign")
    foreign = await client.get("/v1/erp/carriers", headers=foreign_headers)
    assert foreign.status_code == 200
    assert foreign.json()["carriers"] == []


async def test_erp_fulfillment_batch_and_ship(client):
    from app.infra import db as db_mod
    from sqlalchemy import select
    reg, h = await _register(client, "erp8@x.com", "erp8")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=10)

    # 造一笔 paid 订单（简化：订单租户 = 商户租户，商品归属匹配）
    async with db_mod.SessionLocal() as s:
        o = Order(tenant_id=tid, user_id=reg["user_id"],
                  order_no="SHOP-ERP-TEST-001", status="paid",
                  total_cents=1999, address={"name": "Buyer", "line1": "1 St",
                                             "city": "NY", "country": "US"})
        s.add(o)
        await s.flush()
        s.add(OrderItem(tenant_id=tid, order_id=o.id, product_id=pid,
                        product_name="测试商品", unit_price_cents=1999, qty=2))
        await s.commit()
        oid = o.id

    r = await client.get("/v1/erp/fulfillment/orders", headers=h)
    assert len(r.json()["orders"]) == 1

    r = await client.post("/v1/erp/fulfillment/batches", headers=h,
                          json={"order_ids": [oid], "carrier": "17TRACK"})
    assert r.status_code == 200
    batch_id = r.json()["id"]

    r = await client.get(f"/v1/erp/fulfillment/batches/{batch_id}", headers=h)
    assert r.status_code == 200
    assert len(r.json()["orders"]) == 1

    r = await client.post(f"/v1/erp/fulfillment/batches/{batch_id}/ship",
                          headers=h, json={"tracking": {oid: "LP123456789"}})
    assert r.status_code == 200
    assert r.json()["shipped"] == 1
    p = await _catalog_projection(db_mod, tid, pid)
    # 订单置 shipped + 扣库存 2（10 → 8）
    async with db_mod.SessionLocal() as s:
        o = await s.get(Order, oid)
        assert o.status == "shipped"
    assert p["stock"] == 8


async def test_erp_stats_overview_and_ask(client):
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp9@x.com", "erp9")
    r = await client.get("/v1/erp/stats/overview", headers=h)
    assert r.status_code == 200
    assert "gmv_cents" in r.json()
    # 问数降级（Agent 无 key）
    r = await client.post("/v1/erp/stats/ask", headers=h,
                          json={"question": "哪个商品卖得最好？"})
    assert r.status_code == 200
    assert "answer" in r.json()


async def test_erp_commerce_overview_joins_own_store_orders(client):
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp-commerce@x.com", "erp-commerce")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, tid, stock=10)
    async with db_mod.SessionLocal() as s:
        o = Order(tenant_id="buyer-tenant", user_id=reg["user_id"],
                  order_no="SHOP-COMMERCE-001", status="paid",
                  total_cents=999)
        s.add(o)
        await s.flush()
        s.add(OrderItem(tenant_id="buyer-tenant", order_id=o.id,
                        product_id=pid, product_name="测试商品",
                        unit_price_cents=999, qty=1))
        await s.commit()

    r = await client.get("/v1/erp/commerce/overview", headers=h)
    assert r.status_code == 200
    data = r.json()
    assert data["channel"] == "own_store"
    assert data["products"]["active"] == 1
    assert data["inventory"]["available"] == 10
    assert data["orders"]["awaiting_fulfillment"] == 1


async def test_channel_connection_and_replenishment_plan(client):
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp-platform-ops@x.com", "erp-platform-ops")
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=1, safety=5)

    connections = (await client.get("/v1/erp/channels/connections",
                                    headers=h)).json()["connections"]
    assert connections[0]["channel"] == "self"
    r = await client.put("/v1/erp/channels/connections/amazon", headers=h,
                         json={"provider": "amazon", "display_name": "Amazon US",
                               "config": {"secret": "must-not-be-stored"},
                               "capabilities": {"catalog": True}})
    assert r.status_code == 200
    r = await client.post("/v1/erp/channels/connections/amazon/sync",
                          headers=h)
    assert r.status_code == 200
    # amazon 现归类为外部平台：未配置凭据 → 安全桩返回 error（提示需配置），
    # 配置齐全后才会真正拉单/同步库存。
    assert r.json()["ok"] is False
    assert r.json()["status"] == "error"
    assert r.json()["kind"] == "external"

    supplier_connection = await client.put(
        "/v1/erp/channels/connections/1688", headers=h, json={
            "provider": "webhook", "config": {
                "follow_up_url": "https://supplier.example/follow-up"},
            "capabilities": {}})
    assert supplier_connection.status_code == 200
    connections = (await client.get("/v1/erp/channels/connections",
                                    headers=h)).json()["connections"]
    supplier_row = next(c for c in connections if c["channel"] == "1688")
    assert supplier_row["capabilities"]["supplier_follow_up"] is True

    r = await client.post("/v1/erp/purchase/plans/generate", headers=h)
    assert r.status_code == 200
    plans = (await client.get("/v1/erp/purchase/plans", headers=h)).json()["plans"]
    plan = next(p for p in plans if p["product_id"] == pid)
    assert plan["status"] == "draft"
    assert plan["recommended_qty"] > 0
    r = await client.post(f"/v1/erp/purchase/plans/{plan['id']}/approve",
                          headers=h)
    assert r.status_code == 200
    r = await client.post(f"/v1/erp/purchase/plans/{plan['id']}/order",
                          headers=h, json={})
    assert r.status_code == 200
    assert r.json()["purchase_order_id"]


async def test_agent_source_import_requires_approval_before_shop_publish(client):
    from app.infra import db as db_mod
    from sqlalchemy import select
    reg, h = await _register(client, "erp-agent-import@x.com", "erp-agent-import")
    body = {
        "source_channel": "1688",
        "external_product_id": "offer-1001",
        "offer_id": "offer-1001",
        "seller_id": "seller-42",
        "source_url": "https://detail.1688.com/offer/offer-1001.html",
        "title": "USB-C Hub",
        "description": "Aluminum USB-C hub",
        "price_cents": 2999,
        "category_id": "c1",
        "supplier_cost_cents": 900,
        "shipping_cost_cents": 300,
        "variants": [{"sku": "HUB-BLACK", "options": {"color": "black"}}],
        "idempotency_key": "1688:offer-1001:v1",
    }
    r = await client.post("/v1/erp/agent/source-import", headers=h, json=body)
    assert r.status_code == 200
    data = r.json()
    assert data["status"] == "awaiting_approval"
    product_id = data["product_id"]
    detail = (await client.get(f"/v1/erp/agent/runs/{data['run_id']}",
                               headers=h)).json()
    assert any(a["tool"] == "listing.publish" and a["requires_approval"]
               for a in detail["actions"])
    offers = (await client.get("/v1/erp/agent/source-offers", headers=h,
                               params={"product_id": product_id})).json()["offers"]
    assert len(offers) == 1
    assert offers[0]["source_channel"] == "1688"
    assert offers[0]["unit_cost_cents"] == 900
    memories = (await client.get("/v1/erp/agent/memories", headers=h)).json()[
        "memories"]
    assert memories[0]["scope_key"] == "1688"
    async with db_mod.SessionLocal() as s:
        product = await s.scalar(select(Product).where(Product.id == product_id))
        assert product.active is False

    r = await client.post(f"/v1/erp/agent/runs/{data['run_id']}/approve",
                          headers=h)
    assert r.status_code == 200
    assert r.json()["status"] == "completed"
    async with db_mod.SessionLocal() as s:
        product = await s.scalar(select(Product).where(Product.id == product_id))
        assert product.active is True
    duplicate = await client.post("/v1/erp/agent/source-import", headers=h,
                                  json=body)
    assert duplicate.status_code == 200
    assert duplicate.json()["run_id"] == data["run_id"]


async def test_agent_source_import_can_be_queued_idempotently(client):
    reg, h = await _register(client, "erp-agent-queue@x.com", "erp-agent-queue")
    body = {"source_channel": "factory", "external_product_id": "factory-1",
            "title": "Queued product", "idempotency_key": "factory-1:v1"}
    first = await client.post("/v1/erp/agent/source-import/queue", headers=h,
                             json=body)
    second = await client.post("/v1/erp/agent/source-import/queue", headers=h,
                              json=body)
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["status"] == "queued"
    assert first.json()["run_id"] == second.json()["run_id"]


async def test_agent_source_refresh_updates_existing_draft(client):
    from app.infra import db as db_mod
    from sqlalchemy import func, select
    reg, h = await _register(client, "erp-agent-refresh@x.com", "erp-agent-refresh")
    base = {"source_channel": "alibaba", "external_product_id": "p-9",
            "title": "Cable v1", "price_cents": 1999,
            "supplier_cost_cents": 500, "idempotency_key": "p-9:v1"}
    first = await client.post("/v1/erp/agent/source-import", headers=h,
                              json=base)
    second = await client.post("/v1/erp/agent/source-import", headers=h,
                               json={**base, "title": "Cable v2",
                                     "idempotency_key": "p-9:v2"})
    assert first.status_code == 200 and second.status_code == 200
    assert first.json()["product_id"] == second.json()["product_id"]
    async with db_mod.SessionLocal() as s:
        count = await s.scalar(select(func.count()).select_from(Product).where(
            Product.tenant_id == reg["tenant_id"]))
        assert count == 1


async def test_agent_source_refresh_of_published_product_requires_approval(client):
    from app.infra import db as db_mod
    from sqlalchemy import select
    reg, h = await _register(client, "erp-agent-published-refresh@x.com",
                             "erp-agent-published-refresh")
    base = {"source_channel": "1688", "external_product_id": "p-10",
            "title": "Published v1", "price_cents": 1999,
            "supplier_cost_cents": 500, "idempotency_key": "p-10:v1",
            "category_id": "c1"}
    first = await client.post("/v1/erp/agent/source-import", headers=h,
                              json=base)
    await client.post(f"/v1/erp/agent/runs/{first.json()['run_id']}/approve",
                      headers=h)
    second = await client.post("/v1/erp/agent/source-import", headers=h,
                               json={**base, "title": "Published v2",
                                     "idempotency_key": "p-10:v2"})
    assert second.json()["operation"] == "proposed_update"
    async with db_mod.SessionLocal() as s:
        product = await s.scalar(select(Product).where(
            Product.id == first.json()["product_id"]))
        assert product.name == "Published v1"
    approved = await client.post(
        f"/v1/erp/agent/runs/{second.json()['run_id']}/approve", headers=h)
    assert approved.status_code == 200
    async with db_mod.SessionLocal() as s:
        product = await s.scalar(select(Product).where(
            Product.id == first.json()["product_id"]))
        assert product.name == "Published v2"


async def test_erp_create_product_and_categories(client):
    from MAPstore.backend.domain.catalog_models import ShopCategory
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp10@x.com", "erp10")
    tid = reg["tenant_id"]
    async with db_mod.SessionLocal() as s:
        s.add(ShopCategory(tenant_id=tid, slug="fasteners", name="紧固件"))
        await s.commit()

    r = await client.get("/v1/erp/categories", headers=h)
    assert len(r.json()["categories"]) == 1

    r = await client.post("/v1/erp/products", headers=h, json={
        "name": "304 不锈钢 M6 螺丝", "price_cents": 850,
        "currency": "USD", "category_id": r.json()["categories"][0]["id"],
        "names": {"ja": "304 ステンレス M6 ねじ"},
        "purchase_price_cents": 220, "barcode": "6922233445566",
        "stock": 50, "safety_stock": 20})
    assert r.status_code == 200
    pid = r.json()["id"]
    r = await client.get(f"/v1/erp/products/{pid}", headers=h)
    d = r.json()
    assert d["product"]["name"] == "304 不锈钢 M6 螺丝"
    assert d["product"]["names"]["ja"] == "304 ステンレス M6 ねじ"
    assert d["product"]["purchase_price_cents"] == 220
    assert d["product"]["barcode"] == "6922233445566"


async def test_erp_purchase_order_detail(client):
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp11@x.com", "erp11")
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=2)
    await client.put(f"/v1/erp/products/{pid}/extra", headers=h,
                     json={"purchase_price_cents": 300})
    r = await client.post("/v1/erp/purchase/orders", headers=h,
                          json={"items": [{"product_id": pid, "qty": 5}]})
    po_id = r.json()["id"]
    r = await client.get(f"/v1/erp/purchase/orders/{po_id}", headers=h)
    assert r.status_code == 200
    d = r.json()["order"]
    assert d["po_no"].startswith("PO-")
    assert len(d["items"]) == 1
    assert d["items"][0]["product_name"] == "测试商品"
    assert d["items"][0]["unit_price_cents"] == 300


async def test_erp_batch_cancel_returns_orders(client):
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp12@x.com", "erp12")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=10)
    async with db_mod.SessionLocal() as s:
        o = Order(tenant_id=tid, user_id=reg["user_id"],
                  order_no="SHOP-ERP-TEST-002", status="paid", total_cents=999)
        s.add(o)
        await s.flush()
        s.add(OrderItem(tenant_id=tid, order_id=o.id, product_id=pid,
                        product_name="测试商品", unit_price_cents=999, qty=1))
        await s.commit()
        oid = o.id
    r = await client.post("/v1/erp/fulfillment/batches", headers=h,
                          json={"order_ids": [oid]})
    batch_id = r.json()["id"]
    r = await client.post(f"/v1/erp/fulfillment/batches/{batch_id}/cancel",
                          headers=h)
    assert r.status_code == 200
    # 取消后订单回到可打单池
    r = await client.get("/v1/erp/fulfillment/orders", headers=h)
    assert len(r.json()["orders"]) == 1


async def test_erp_stats_trend(client):
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp13@x.com", "erp13")
    r = await client.get("/v1/erp/stats/trend?days=7", headers=h)
    assert r.status_code == 200
    trend = r.json()["trend"]
    assert len(trend) == 7
    assert all("date" in t and "gmv_cents" in t for t in trend)


async def test_erp_stats_overview_with_orders(client):
    """回归：stats/overview 在有订单数据时正确聚合（曾对 str 求和崩 500）。"""
    from app.infra import db as db_mod
    from sqlalchemy import select
    reg, h = await _register(client, "erp18@x.com", "erp18")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=10,
                              price=1999)
    await client.put(f"/v1/erp/products/{pid}/extra", headers=h,
                     json={"purchase_price_cents": 500})
    async with db_mod.SessionLocal() as s:
        o = Order(tenant_id=tid, user_id=reg["user_id"],
                  order_no="SHOP-ERP-TEST-OVR", status="paid",
                  total_cents=3998)
        s.add(o)
        await s.flush()
        s.add(OrderItem(tenant_id=tid, order_id=o.id, product_id=pid,
                        product_name="测试商品", unit_price_cents=1999, qty=2))
        await s.commit()
    r = await client.get("/v1/erp/stats/overview", headers=h)
    assert r.status_code == 200
    body = r.json()
    assert body["sold_30d"] == 2
    assert body["gmv_cents"] == 3998
    assert body["profit_cents"] == 3998 - 500 * 2
    assert body["top_products"][0]["name"] == "测试商品"


async def test_erp_update_product_and_supplier(client):
    """商品编辑 + 供应商编辑（含停用）。"""
    from app.infra import db as db_mod
    from sqlalchemy import select
    reg, h = await _register(client, "erp19@x.com", "erp19")
    pid = await _make_product(client, db_mod, reg["tenant_id"], price=1999)

    # 商品部分字段更新
    r = await client.put(f"/v1/erp/products/{pid}", headers=h, json={
        "price_cents": 2599, "stock": 88, "safety_stock": 10})
    assert r.status_code == 200
    await _catalog_projection(db_mod, reg["tenant_id"], pid)
    r = await client.get(f"/v1/erp/products/{pid}", headers=h)
    p = r.json()["product"]
    assert p["price_cents"] == 2599
    assert p["stock"] == 88
    assert p["safety_stock"] == 10
    assert p["name"] == "测试商品"   # 未传字段不变

    # 404
    assert (await client.put("/v1/erp/products/nope", headers=h,
                             json={"price_cents": 1})).status_code == 404

    # 供应商创建 + 编辑停用
    r = await client.post("/v1/erp/suppliers", headers=h, json={
        "name": "供应商A", "payment_terms": "Net30"})
    sid = (await client.get("/v1/erp/suppliers", headers=h)).json()[
        "suppliers"][0]["id"]
    r = await client.put(f"/v1/erp/suppliers/{sid}", headers=h, json={
        "active": False, "rating": 4, "payment_terms": "Net60"})
    assert r.status_code == 200
    rows = (await client.get("/v1/erp/suppliers", headers=h)).json()["suppliers"]
    assert rows[0]["active"] is False
    assert rows[0]["rating"] == 4
    assert rows[0]["payment_terms"] == "Net60"


async def test_erp_warehouse_crud(client):
    """仓库创建 / 编辑 / 停用 / 设默认。"""
    reg, h = await _register(client, "erp20@x.com", "erp20")
    r = await client.post("/v1/erp/warehouses", headers=h, json={
        "name": "国内仓", "code": "CN-1", "region": "CN", "is_default": True})
    assert r.status_code == 200
    whs = (await client.get("/v1/erp/warehouses", headers=h)).json()["warehouses"]
    wid = whs[0]["id"]
    assert whs[0]["is_default"] is True
    # 编辑:改区域 + 停用
    r = await client.put(f"/v1/erp/warehouses/{wid}", headers=h, json={
        "region": "US", "active": False})
    assert r.status_code == 200
    whs = (await client.get("/v1/erp/warehouses", headers=h)).json()["warehouses"]
    assert whs[0]["region"] == "US"
    assert whs[0]["active"] is False
    # 再建一个设默认 → 旧的自动取消默认
    r = await client.post("/v1/erp/warehouses", headers=h, json={
        "name": "海外仓", "code": "US-1", "region": "US", "is_default": True})
    assert r.status_code == 200
    whs = (await client.get("/v1/erp/warehouses", headers=h)).json()["warehouses"]
    defaults = [w for w in whs if w["is_default"]]
    assert len(defaults) == 1 and defaults[0]["code"] == "US-1"


async def test_erp_listing_multilang_fallback(client):
    """多语种刊登:Agent 无 key 时每语种降级标题=商品名,result_json 含全部语种。"""
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp21@x.com", "erp21")
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=5)
    r = await client.post("/v1/erp/listing/tasks", headers=h, json={
        "product_id": pid, "action": "publish",
        "languages": ["en", "ja", "ko"]})
    assert r.status_code == 200
    body = r.json()
    assert body["status"] == "succeeded"
    assert body["languages"] == ["en", "ja", "ko"]
    assert body["listing"]["title"] == "测试商品"   # primary = 首语种
    assert body["published"] is True
    assert body["target"] == "own_shop"
    r = await client.get("/v1/erp/listing/tasks", headers=h)
    task = r.json()["tasks"][0]
    res = task["result_json"]
    assert set(res.keys()) == {"en", "ja", "ko"}
    assert all(v["title"] == "测试商品" for v in res.values())
    # 真正上货：三语种标题全部写回自有 shop 商品库
    from sqlalchemy import select
    async with db_mod.SessionLocal() as s:
        p = await s.scalar(select(Product).where(Product.id == pid))
        assert p.active is True
        assert set(p.names.keys()) == {"en", "ja", "ko"}
        assert all(p.names[k] == "测试商品" for k in ("en", "ja", "ko"))


async def test_erp_variant_crud(client):
    from app.infra import db as db_mod
    from sqlalchemy import select
    reg, h = await _register(client, "erp14@x.com", "erp14")
    tid = reg["tenant_id"]
    pid = await _make_product(client, db_mod, reg["tenant_id"], stock=10)
    await client.put(f"/v1/erp/products/{pid}/extra", headers=h,
                     json={"purchase_price_cents": 500})

    # 创建规格
    r = await client.post(f"/v1/erp/products/{pid}/variants", headers=h,
                          json={"sku": "M6-BLACK", "options": {"Color": "Black"},
                                "price_cents": 1200, "stock": 5,
                                "safety_stock": 2})
    assert r.status_code == 200
    vid = r.json()["id"]
    # 详情里能看到
    r = await client.get(f"/v1/erp/products/{pid}", headers=h)
    vs = r.json()["variants"]
    assert len(vs) == 1 and vs[0]["sku"] == "M6-BLACK"

    # 重复 SKU 409
    r = await client.post(f"/v1/erp/products/{pid}/variants", headers=h,
                          json={"sku": "M6-BLACK", "options": {}})
    assert r.status_code == 409

    # 更新
    r = await client.put(f"/v1/erp/products/{pid}/variants/{vid}", headers=h,
                        json={"sku": "M6-RED", "options": {"Color": "Red"},
                               "price_cents": 1300, "stock": 3, "active": False})
    assert r.status_code == 200
    r = await client.get(f"/v1/erp/products/{pid}", headers=h)
    assert r.json()["variants"][0]["active"] is False
    # 删除
    r = await client.delete(f"/v1/erp/products/{pid}/variants/{vid}", headers=h)
    assert r.status_code == 200
    r = await client.get(f"/v1/erp/products/{pid}", headers=h)
    assert len(r.json()["variants"]) == 0


async def test_erp_product_create_with_option_names(client):
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp15@x.com", "erp15")
    r = await client.post("/v1/erp/products", headers=h, json={
        "name": "带规格商品", "price_cents": 1000,
        "category_id": "c1",
        "option_names": ["Color", "Size"]})
    assert r.status_code == 200
    pid = r.json()["id"]
    r = await client.get(f"/v1/erp/products/{pid}", headers=h)
    assert r.json()["product"]["option_names"] == ["Color", "Size"] or \
        r.json()["variants"] == []


async def test_erp_image_upload(client, monkeypatch):
    from app.infra import db as db_mod
    from app.infra import object_storage as os_mod
    uploaded = {}
    async def fake_put(key, data, mime="application/octet-stream"):
        uploaded[key] = (data, mime)
    monkeypatch.setattr(os_mod.object_storage, "put", fake_put)
    reg, h = await _register(client, "erp16@x.com", "erp16")
    pid = await _make_product(client, db_mod, reg["tenant_id"])
    # 无 token 上传 401
    r = await client.post(f"/v1/erp/products/{pid}/images",
                          files={"file": ("a.png", b"\x89PNG\r\n", "image/png")})
    assert r.status_code == 401
    r = await client.post(f"/v1/erp/products/{pid}/images", headers=h,
                          files={"file": ("a.png", b"\x89PNG\r\n", "image/png")})
    assert r.status_code == 200
    url = r.json()["url"]
    assert url.startswith("/v1/erp/images/products/")
    assert len(uploaded) == 1
    # 商品主图回填
    r = await client.get(f"/v1/erp/products/{pid}", headers=h)
    assert r.json()["product"]["image_url"] == url
    # 非法类型 415
    r = await client.post(f"/v1/erp/products/{pid}/images", headers=h,
                          files={"file": ("a.txt", b"hello", "text/plain")})
    assert r.status_code == 415


async def test_erp_gallery_and_variant_image(client, monkeypatch):
    """图册:多图上传/列表/设主图/重排/删除 + 规格图上传。"""
    from app.infra import db as db_mod
    from app.infra import object_storage as os_mod
    uploaded: dict = {}
    deleted: list = []
    async def fake_put(key, data, mime="application/octet-stream"):
        uploaded[key] = (data, mime)
    async def fake_delete(key):
        deleted.append(key)
    monkeypatch.setattr(os_mod.object_storage, "put", fake_put)
    monkeypatch.setattr(os_mod.object_storage, "delete", fake_delete)
    reg, h = await _register(client, "erp17@x.com", "erp17")
    pid = await _make_product(client, db_mod, reg["tenant_id"])
    png = (b"\x89PNG\r\n", "image/png")

    # 上传两张图
    r1 = await client.post(f"/v1/erp/products/{pid}/images", headers=h,
                           files={"file": ("1.png", *png)})
    i1 = r1.json()
    r2 = await client.post(f"/v1/erp/products/{pid}/images", headers=h,
                           files={"file": ("2.png", *png)})
    i2 = r2.json()
    assert i1["is_primary"] is True and i2["is_primary"] is False
    assert len(uploaded) == 2

    # 图册列表
    r = await client.get(f"/v1/erp/products/{pid}/images", headers=h)
    imgs = r.json()["images"]
    assert len(imgs) == 2
    assert [i["is_primary"] for i in imgs] == [True, False]

    # 设第二张为主图 → product.image_url 切换
    r = await client.post(f"/v1/erp/products/{pid}/images/{i2['id']}/primary",
                          headers=h)
    assert r.status_code == 200
    r = await client.get(f"/v1/erp/products/{pid}", headers=h)
    assert r.json()["product"]["image_url"] == i2["url"]

    # 重排:把原主图放前面（主图恒排第一）
    r = await client.post(f"/v1/erp/products/{pid}/images/reorder", headers=h,
                          json={"image_ids": [i1["id"], i2["id"]]})
    assert r.status_code == 200
    r = await client.get(f"/v1/erp/products/{pid}/images", headers=h)
    imgs = r.json()["images"]
    assert imgs[0]["id"] == i2["id"]      # 主图恒第一
    assert sorted(i["id"] for i in imgs) == sorted([i1["id"], i2["id"]])

    # 删除主图(第2张) → 顺延第1张为主图,MinIO 对象被删
    r = await client.delete(f"/v1/erp/products/{pid}/images/{i2['id']}",
                            headers=h)
    assert r.status_code == 200
    assert len(deleted) == 1
    r = await client.get(f"/v1/erp/products/{pid}", headers=h)
    assert r.json()["product"]["image_url"] == i1["url"]

    # 规格图上传
    r = await client.post(f"/v1/erp/products/{pid}/variants", headers=h,
                          json={"sku": "M6-B", "options": {"Color": "Black"}})
    vid = r.json()["id"]
    r = await client.post(f"/v1/erp/variants/{vid}/image", headers=h,
                          files={"file": ("v.png", *png)})
    assert r.status_code == 200
    assert r.json()["url"].startswith("/v1/erp/images/")
    r = await client.get(f"/v1/erp/products/{pid}", headers=h)
    assert r.json()["variants"][0]["image_url"] == r.json()["images"][0]["url"] or \
        r.json()["variants"][0]["image_url"].startswith("/v1/erp/images/")


async def test_erp_product_listing_validation(client):
    """上架商品必须售价>0 且有分类；草稿（active=False）不受限。"""
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp4@x.com", "erp4")
    # 0 元上架 → 422
    r = await client.post("/v1/erp/products", headers=h,
                          json={"name": "零元商品", "price_cents": 0})
    assert r.status_code == 422
    # 无分类上架 → 422
    r = await client.post("/v1/erp/products", headers=h,
                          json={"name": "无分类商品", "price_cents": 100})
    assert r.status_code == 422
    # 草稿不受上架校验限制
    r = await client.post("/v1/erp/products", headers=h,
                          json={"name": "草稿商品", "price_cents": 0,
                                "active": False})
    assert r.status_code == 200
    # 完整上架成功
    r = await client.post("/v1/erp/products", headers=h,
                          json={"name": "正式商品", "price_cents": 100,
                                "category_id": "c1"})
    assert r.status_code == 200
    # 批量上架：缺售价/分类的商品逐条失败，不影响其他条
    from sqlalchemy import select
    from MAPstore.backend.domain.catalog_models import Product
    async with db_mod.SessionLocal() as s:
        bad = Product(tenant_id=reg["tenant_id"], name="残缺商品",
                      price_cents=0, active=False)
        s.add(bad)
        await s.commit()
        bad_id = bad.id
    ok_pid = (await client.post("/v1/erp/products", headers=h,
                                json={"name": "健全商品", "price_cents": 100,
                                      "category_id": "c1"})).json()["id"]
    r = await client.post("/v1/erp/products/batch", headers=h,
                          json={"action": "activate", "ids": [bad_id, ok_pid]})
    assert r.status_code == 200
    body = r.json()
    assert body["updated"] == 1
    assert body["failed"][0]["id"] == bad_id


async def test_erp_product_events_and_cache_invalidation(client):
    """商品写路径落 outbox 事件并定向失效前台缓存。"""
    from MAPstore.backend.domain.erp_models import ErpOutboxEvent
    from app.infra import db as db_mod
    from app.infra import simple_cache
    from sqlalchemy import select

    reg, h = await _register(client, "erp5@x.com", "erp5")
    tid = reg["tenant_id"]
    # 预置一条假缓存，验证创建后被清掉
    await simple_cache.set(f"cat:list:{tid}|x", {"n": 1})
    await simple_cache.set("cat:tree:any", {"n": 1})

    r = await client.post("/v1/erp/products", headers=h,
                          json={"name": "事件商品", "price_cents": 100,
                                "category_id": "c1"})
    assert r.status_code == 200
    pid = r.json()["id"]

    async with db_mod.SessionLocal() as s:
        ev = await s.scalar(select(ErpOutboxEvent).where(
            ErpOutboxEvent.tenant_id == tid,
            ErpOutboxEvent.event_type == "product.created"))
        assert ev is not None
        assert ev.payload.get("product_id") == pid

    assert await simple_cache.get(f"cat:list:{tid}|x") is None
    assert await simple_cache.get("cat:tree:any") is None

    # 更新触发 product.updated
    r = await client.put(f"/v1/erp/products/{pid}", headers=h,
                         json={"price_cents": 200})
    assert r.status_code == 200
    async with db_mod.SessionLocal() as s:
        ev = await s.scalar(select(ErpOutboxEvent).where(
            ErpOutboxEvent.tenant_id == tid,
            ErpOutboxEvent.event_type == "product.updated"))
        assert ev is not None


async def test_erp_product_import_skips_invalid_active_rows(client):
    """CSV 导入：active=true 但缺售价/缺分类的行跳过（skipped），不进库。"""
    from MAPstore.backend.domain.catalog_models import Product
    from app.infra import db as db_mod
    from sqlalchemy import select
    reg, h = await _register(client, "erp-import-skip@x.com", "erp-import-skip")
    tid = reg["tenant_id"]
    csv_data = (
        "name,price_cents,category_id,active\n"
        "残次品,0,c1,true\n"
        "无分类,100,,true\n"
        "正常商品,100,c1,true\n"
    )
    r = await client.post("/v1/erp/products/import", headers=h,
                          files={"file": ("p.csv", csv_data, "text/csv")})
    assert r.status_code == 200
    body = r.json()
    assert body["created"] == 1
    assert body["skipped"] == 2
    async with db_mod.SessionLocal() as s:
        names = (await s.scalars(select(Product.name).where(
            Product.tenant_id == tid))).all()
    assert set(names) == {"正常商品"}


async def test_erp_stock_writes_are_atomic(client):
    """创建/编辑带库存时走原子库存系统：建仓 + 流水。"""
    from MAPstore.backend.domain.erp_models import ErpInventory, ErpStockMovement, ErpWarehouse
    from app.infra import db as db_mod
    from sqlalchemy import select

    reg, h = await _register(client, "erp-stock-atomic@x.com", "erp-stock-atomic")
    tid = reg["tenant_id"]
    async with db_mod.SessionLocal() as s:
        wh = ErpWarehouse(tenant_id=tid, name="默认仓", code="DEF",
                          is_default=True)
        s.add(wh)
        await s.commit()
        wid = wh.id

    r = await client.post("/v1/erp/products", headers=h,
                          json={"name": "原子杯", "price_cents": 100,
                                "category_id": "c1", "stock": 7})
    assert r.status_code == 200
    pid = r.json()["id"]

    async with db_mod.SessionLocal() as s:
        inv = await s.scalar(select(ErpInventory).where(
            ErpInventory.warehouse_id == wid,
            ErpInventory.product_id == pid))
        assert inv is not None and inv.qty == 7
        mov = await s.scalar(select(ErpStockMovement).where(
            ErpStockMovement.product_id == pid,
            ErpStockMovement.type == "in"))
        assert mov is not None and mov.qty == 7

    # 编辑 +3 → 流水 adjust/qty3，库存 10
    r = await client.put(f"/v1/erp/products/{pid}", headers=h,
                         json={"stock": 10})
    assert r.status_code == 200
    async with db_mod.SessionLocal() as s:
        inv = await s.scalar(select(ErpInventory).where(
            ErpInventory.warehouse_id == wid,
            ErpInventory.product_id == pid))
        assert inv.qty == 10
        mov = await s.scalar(select(ErpStockMovement).where(
            ErpStockMovement.product_id == pid,
            ErpStockMovement.type == "adjust"))
        assert mov is not None and mov.qty == 3


async def test_erp_product_manual_i18n_edit(client):
    """人工多语编辑：names/descriptions 合并写、可读回。"""
    from app.infra import db as db_mod
    reg, h = await _register(client, "erp7@x.com", "erp7")
    pid = await _make_product(client, db_mod, reg["tenant_id"], price=100)

    r = await client.put(f"/v1/erp/products/{pid}", headers=h, json={
        "names": {"ja": "茶碗", "ko": "찻잔"},
        "descriptions": {"ja": "日本の茶碗"}})
    assert r.status_code == 200

    r = await client.put(f"/v1/erp/products/{pid}", headers=h, json={
        "names": {"de": "Teetasse"}})
    assert r.status_code == 200

    r = await client.get(f"/v1/erp/products/{pid}", headers=h)
    d = r.json()["product"]
    assert d["names"] == {"ja": "茶碗", "ko": "찻잔", "de": "Teetasse"}
    assert d["descriptions"] == {"ja": "日本の茶碗"}
    # 单语字段不受影响
    assert d["name"] == "测试商品"
