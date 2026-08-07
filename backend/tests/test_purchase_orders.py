"""#25：采购 PO 闭环 —— 建单 → 下单 → 到仓自动校准库存。"""
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select

from app.domain.models import (Product, ProductVariant, PurchaseOrder,
                               PurchaseOrderLine, Tenant, User,
                               PLATFORM_TENANT_SLUG)


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant_name})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email="po-boss@x.com"):
    cred, _ = await _register(client, email, "po-desk")
    user = await db_session.scalar(select(User).where(User.email == email))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def _ensure_platform(db_session):
    pt = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if not pt:
        pt = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                    plan="enterprise")
        db_session.add(pt)
        await db_session.commit()
    return pt


async def _seed_product(db_session, stock=2, with_variant=False):
    pt = await _ensure_platform(db_session)
    p = Product(tenant_id=pt.id, name="PO Test Mug", price_cents=1999,
                stock=stock, currency="USD")
    db_session.add(p)
    await db_session.flush()
    variant = None
    if with_variant:
        variant = ProductVariant(
            product_id=p.id, tenant_id=pt.id, sku="MUG-RED-S",
            options={"Color": "Red", "Size": "S"},
            price_cents=1999, stock=1)
        db_session.add(variant)
        await db_session.flush()
    await db_session.commit()
    return p, variant


@pytest.mark.asyncio
async def test_po_receive_increases_product_stock(client, db_session):
    h = await _make_admin(client, db_session)
    product, _ = await _seed_product(db_session, stock=2)

    created = await client.post("/v1/platform/purchase-orders", headers=h, json={
        "supplier": "Shenzhen Factory A",
        "expected_at": (datetime.utcnow() + timedelta(days=7)).isoformat(),
        "note": "restock mugs",
        "lines": [{"product_id": product.id, "qty": 10}],
    })
    assert created.status_code == 200, created.text
    po = created.json()
    assert po["status"] == "draft"
    assert po["po_no"].startswith("PO-")
    assert len(po["lines"]) == 1

    submitted = await client.post(
        f"/v1/platform/purchase-orders/{po['id']}/submit", headers=h)
    assert submitted.status_code == 200, submitted.text
    assert submitted.json()["status"] == "ordered"

    received = await client.post(
        f"/v1/platform/purchase-orders/{po['id']}/receive", headers=h,
        json={"lines": [{"line_id": po["lines"][0]["id"], "qty": 10}]})
    assert received.status_code == 200, received.text
    body = received.json()
    assert body["status"] == "received"
    assert body["lines"][0]["received_qty"] == 10

    await db_session.refresh(product)
    assert product.stock == 12  # 2 + 10


@pytest.mark.asyncio
async def test_po_receive_increases_variant_stock(client, db_session):
    h = await _make_admin(client, db_session, "po-boss2@x.com")
    product, variant = await _seed_product(db_session, stock=0, with_variant=True)

    created = (await client.post("/v1/platform/purchase-orders", headers=h, json={
        "supplier": "OEM B",
        "lines": [{"product_id": product.id, "variant_id": variant.id, "qty": 5}],
    })).json()
    await client.post(f"/v1/platform/purchase-orders/{created['id']}/submit",
                      headers=h)
    r = await client.post(
        f"/v1/platform/purchase-orders/{created['id']}/receive", headers=h,
        json={"lines": [{"line_id": created["lines"][0]["id"], "qty": 5}]})
    assert r.status_code == 200, r.text
    await db_session.refresh(variant)
    assert variant.stock == 6  # 1 + 5


@pytest.mark.asyncio
async def test_po_partial_receive_stays_ordered(client, db_session):
    h = await _make_admin(client, db_session, "po-boss3@x.com")
    product, _ = await _seed_product(db_session, stock=0)

    created = (await client.post("/v1/platform/purchase-orders", headers=h, json={
        "supplier": "OEM C",
        "lines": [{"product_id": product.id, "qty": 8}],
    })).json()
    await client.post(f"/v1/platform/purchase-orders/{created['id']}/submit",
                      headers=h)
    r = await client.post(
        f"/v1/platform/purchase-orders/{created['id']}/receive", headers=h,
        json={"lines": [{"line_id": created["lines"][0]["id"], "qty": 3}]})
    assert r.status_code == 200
    assert r.json()["status"] == "partial"
    await db_session.refresh(product)
    assert product.stock == 3


@pytest.mark.asyncio
async def test_po_cancel_draft(client, db_session):
    h = await _make_admin(client, db_session, "po-boss4@x.com")
    product, _ = await _seed_product(db_session)
    created = (await client.post("/v1/platform/purchase-orders", headers=h, json={
        "supplier": "OEM D",
        "lines": [{"product_id": product.id, "qty": 1}],
    })).json()
    r = await client.post(
        f"/v1/platform/purchase-orders/{created['id']}/cancel", headers=h)
    assert r.status_code == 200
    assert r.json()["status"] == "cancelled"
