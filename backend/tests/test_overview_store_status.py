"""#30/#32：store_status 绿地标识 + overview 分租户下钻。"""
import pytest
from sqlalchemy import select

from thor.domain.models import SellerShop, Tenant, User, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.domain.commerce_order_models import Order


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant_name})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email="ov-boss@x.com"):
    cred, _ = await _register(client, email, "ov-desk")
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
async def test_overview_greenfield_when_no_paid_orders(client, db_session):
    h = await _make_admin(client, db_session)
    await _ensure_platform(db_session)
    ov = (await client.get("/v1/platform/overview", headers=h)).json()
    assert ov["shop"]["store_status"] == "greenfield"
    assert ov["shop"]["store_status_label"] in ("未开张", "greenfield")


@pytest.mark.asyncio
async def test_overview_active_after_paid_order(client, db_session):
    h = await _make_admin(client, db_session, "ov-active@x.com")
    pt = await _ensure_platform(db_session)
    # 造一笔已支付真实单
    db_session.add(Order(
        tenant_id=pt.id, user_id="u1", order_no="SHOP-OV-1",
        status="paid", is_test=False, currency="USD", total_cents=1999))
    await db_session.commit()
    ov = (await client.get("/v1/platform/overview", headers=h)).json()
    assert ov["shop"]["store_status"] == "active"


@pytest.mark.asyncio
async def test_overview_tenant_breakdown(client, db_session):
    h = await _make_admin(client, db_session, "ov-ten@x.com")
    pt = await _ensure_platform(db_session)
    other = Tenant(name="租户B", slug="tenant-b-ov", plan="pro")
    internal_only = Tenant(name="内部租户", slug="internal-ov", plan="pro")
    db_session.add(other)
    db_session.add(internal_only)
    await db_session.flush()
    db_session.add_all([
        SellerShop(tenant_id=pt.id, store_name="平台自营",
                   store_slug="platform-ov", status="active"),
        SellerShop(tenant_id=other.id, store_name="租户B店铺",
                   store_slug="tenant-b-shop-ov", status="active"),
    ])
    db_session.add(Order(
        tenant_id=pt.id, user_id="u1", order_no="SHOP-OV-PT",
        status="paid", is_test=False, currency="USD", total_cents=5000))
    db_session.add(Order(
        tenant_id=other.id, user_id="u2", order_no="SHOP-OV-OB",
        status="paid", is_test=False, currency="USD", total_cents=3000))
    db_session.add(Product(tenant_id=pt.id, name="A", price_cents=100,
                           stock=1, currency="USD"))
    await db_session.commit()

    ov = (await client.get("/v1/platform/overview?by_tenant=1", headers=h)).json()
    rows = ov["shop"]["by_tenant"]
    assert len(rows) == 2
    by_id = {r["tenant_id"]: r for r in rows}
    assert internal_only.id not in by_id
    assert by_id[pt.id]["gmv_cents"] == 5000
    assert by_id[other.id]["gmv_cents"] == 3000

    filtered = (await client.get(
        f"/v1/platform/overview?tenant_id={other.id}", headers=h)).json()
    assert filtered["shop"]["gmv_cents"] == 3000
    assert filtered["shop"]["filter_tenant_id"] == other.id
