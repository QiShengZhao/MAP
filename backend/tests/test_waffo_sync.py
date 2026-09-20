"""#28：waffo_product_id 同步与互查。"""
import pytest
from sqlalchemy import select

from thor.domain.models import Tenant, PLATFORM_TENANT_SLUG
from MAPstore.backend.domain.catalog_models import Product


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": tenant_name})
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return cred, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email="waffo-boss@x.com"):
    cred, _ = await _register(client, email, "waffo-desk")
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
async def test_sync_waffo_fills_product_id(client, db_session, monkeypatch):
    h = await _make_admin(client, db_session)
    pt = await _ensure_platform(db_session)
    p = Product(tenant_id=pt.id, name="Digital Pack", price_cents=1999,
                currency="USD", stock=99, active=True,
                payment_provider="waffo", waffo_product_id="")
    db_session.add(p)
    await db_session.commit()

    created = {}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def list_stores(self):
            return [{"id": "STO_test", "name": "MAP"}]

        async def create_onetime_product(self, store_id, name, amount,
                                         currency="USD", metadata=None,
                                         description=""):
            pid = f"PROD_{name[:8].replace(' ', '')}"
            created[pid] = {"id": pid, "name": name, "storeId": store_id,
                            "metadata": metadata or {}}
            return created[pid]

        async def publish_onetime_product(self, product_id):
            return {"id": product_id, "status": "active"}

        async def get_onetime_product(self, product_id):
            return created.get(product_id)

    monkeypatch.setattr(
        "MAPstore.backend.platform_services.shop_waffo_sync.PancakeClient",
        FakeClient)
    from thor_platform.config import settings as cfg
    monkeypatch.setattr(cfg, "WAFFO_STORE_ID", "STO_test")

    r = await client.post("/v1/platform/products/sync-waffo", headers=h)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["synced"] >= 1
    await db_session.refresh(p)
    assert p.waffo_product_id.startswith("PROD_")

    lookup = await client.get(
        f"/v1/platform/products/{p.id}/waffo", headers=h)
    assert lookup.status_code == 200, lookup.text
    data = lookup.json()
    assert data["waffo_product_id"] == p.waffo_product_id
    assert data["remote"]["id"] == p.waffo_product_id
    assert data["remote"]["metadata"]["map_product_id"] == p.id


@pytest.mark.asyncio
async def test_sync_skips_stripe_and_already_mapped(client, db_session,
                                                    monkeypatch):
    h = await _make_admin(client, db_session, "waffo2@x.com")
    pt = await _ensure_platform(db_session)
    mapped = Product(tenant_id=pt.id, name="Already", price_cents=500,
                     currency="USD", stock=1, active=True,
                     payment_provider="waffo",
                     waffo_product_id="PROD_existing")
    stripe = Product(tenant_id=pt.id, name="Physical", price_cents=900,
                     currency="USD", stock=1, active=True,
                     payment_provider="stripe", waffo_product_id="")
    db_session.add_all([mapped, stripe])
    await db_session.commit()

    calls = {"n": 0}

    class FakeClient:
        def __init__(self, *a, **k):
            pass

        async def list_stores(self):
            return [{"id": "STO_test"}]

        async def create_onetime_product(self, *a, **k):
            calls["n"] += 1
            return {"id": "PROD_x"}

        async def publish_onetime_product(self, product_id):
            return {"id": product_id}

    monkeypatch.setattr(
        "MAPstore.backend.platform_services.shop_waffo_sync.PancakeClient",
        FakeClient)
    r = await client.post("/v1/platform/products/sync-waffo", headers=h)
    assert r.status_code == 200
    assert r.json()["synced"] == 0
    assert calls["n"] == 0
