"""#26：商城运营自动化 —— 低库存巡检 / 补货预警 / 汇率登记。"""
from datetime import datetime

import pytest
from sqlalchemy import select

from thor.domain.models import Tenant, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import FxRate, OpsAutomationRun, Product


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant_name})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email="auto-boss@x.com"):
    cred, _ = await _register(client, email, "auto-desk")
    from thor.domain.models import User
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


@pytest.mark.asyncio
async def test_low_stock_patrol_creates_draft_po_and_run(client, db_session):
    h = await _make_admin(client, db_session)
    pt = await _ensure_platform(db_session)
    p = Product(tenant_id=pt.id, name="Low Stock Widget", price_cents=999,
                stock=0, safety_stock=5, currency="USD", active=True)
    db_session.add(p)
    await db_session.commit()

    r = await client.post("/v1/platform/automation/run", headers=h,
                          json={"kinds": ["low_stock_patrol"]})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["runs"]
    run = body["runs"][0]
    assert run["kind"] == "low_stock_patrol"
    assert run["status"] == "completed"
    assert run["action_count"] >= 1

    from MAPstore.backend.domain.catalog_models import PurchaseOrder
    pos = (await db_session.scalars(select(PurchaseOrder).where(
        PurchaseOrder.status == "draft"))).all()
    assert any(po.note and "auto:low_stock" in po.note for po in pos)

    ov = (await client.get("/v1/platform/overview", headers=h)).json()
    auto = ov["shop"]["automation"]
    assert auto["total_runs"] >= 1
    assert auto["actions_today"] >= 1


@pytest.mark.asyncio
async def test_fx_patrol_upserts_rates(client, db_session):
    h = await _make_admin(client, db_session, "auto-fx@x.com")
    await _ensure_platform(db_session)

    r = await client.post("/v1/platform/automation/run", headers=h,
                          json={"kinds": ["fx_reprice"]})
    assert r.status_code == 200, r.text
    run = r.json()["runs"][0]
    assert run["kind"] == "fx_reprice"
    assert run["status"] == "completed"
    assert run["action_count"] >= 1

    rates = (await db_session.scalars(select(FxRate))).all()
    codes = {x.currency for x in rates}
    assert "EUR" in codes and "JPY" in codes

    listed = await client.get("/v1/platform/fx-rates", headers=h)
    assert listed.status_code == 200
    assert len(listed.json()["rates"]) >= 2


@pytest.mark.asyncio
async def test_automation_runs_list(client, db_session):
    h = await _make_admin(client, db_session, "auto-list@x.com")
    await _ensure_platform(db_session)
    await client.post("/v1/platform/automation/run", headers=h,
                      json={"kinds": ["low_stock_patrol"]})
    listed = await client.get("/v1/platform/automation/runs", headers=h)
    assert listed.status_code == 200
    assert listed.json()["runs"]
