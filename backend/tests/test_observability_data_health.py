"""#40/#42：管道心跳观测 + 数据健康基线。"""
import pytest
from sqlalchemy import select

from thor_platform.config import settings
from thor.domain.models import BillingAccount, PLATFORM_TENANT_SLUG, Tenant, User
from MAPstore.backend.domain.catalog_models import Product, ProductVariant


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    r = await client.post("/v1/auth/register",
                          json={**cred, "tenant_name": tenant_name})
    assert r.status_code in (200, 201), r.text
    body = r.json()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return body, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email="obs-boss@x.com"):
    body, _ = await _register(client, email, "obs-desk")
    user = await db_session.scalar(select(User).where(User.email == email))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login",
                             json={"email": email,
                                   "password": "Str0ng!Passw0rd"})).json()[
        "access_token"]
    return body, {"Authorization": f"Bearer {tok}"}


@pytest.mark.asyncio
async def test_register_seeds_billing_account(client, db_session):
    body, _ = await _register(client, "bill-seed@x.com", "bill-seed")
    acc = await db_session.get(BillingAccount, body["tenant_id"])
    assert acc is not None


@pytest.mark.asyncio
async def test_pipeline_and_data_health_endpoints(client, db_session, redis):
    _, h = await _make_admin(client, db_session)
    from thor.platform_services.pipeline_health import beat
    await beat("event-relay", redis)
    await beat("audit-writer", redis)
    await beat("risk-consumer", redis)
    await beat("scheduler", redis)
    await beat("outcome_settler", redis)
    await beat("analytics_pg_sync", redis)
    # routine_load_monitor is enabled by default and therefore its dedicated
    # heartbeat is part of the healthy pipeline baseline.
    await beat("doris_routine_load", redis)

    pipes = (await client.get("/v1/platform/observability/pipelines",
                              headers=h)).json()
    assert pipes["status"] == "ok"
    assert pipes["unhealthy"] == 0

    health = (await client.get("/v1/platform/data-health", headers=h)).json()
    assert "counts" in health and "active_products" in health["counts"]
    assert health["store_status"] in {"active", "greenfield"}

    seeded = (await client.post("/v1/platform/data-health/seed-baseline",
                                headers=h)).json()
    assert "report" in seeded
    assert seeded["mode"] == "live_snapshot"
    assert seeded["baseline_seeded"] is False
    assert "active_skus" in seeded["report"]["counts"]


@pytest.mark.asyncio
async def test_commerce_health_reports_store_services(
        client, db_session, monkeypatch):
    _, h = await _make_admin(client, db_session, "commerce-health@x.com")

    async def ready(name, base_url):
        return {"name": name, "ok": True, "status_code": 200,
                "latency_ms": 1.0, "detail": "ready"}

    monkeypatch.setattr("thor.platform.api.routes_platform_ops._probe_commerce_service",
                        ready)
    for key in ("CATALOG_SERVICE_URL", "ORDER_SERVICE_URL",
                "ERP_SERVICE_URL", "SUPPORT_SERVICE_URL"):
        monkeypatch.setattr(settings, key, "http://service")
    response = await client.get("/v1/platform/commerce-health", headers=h)
    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ok"
    assert {row["name"] for row in body["services"]} == {
        "platform-api", "catalog", "order", "erp", "support"}


@pytest.mark.asyncio
async def test_admin_product_uses_active_sku_stock(client, db_session):
    _, h = await _make_admin(client, db_session, "sku-admin@x.com")
    platform = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if platform is None:
        platform = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                          plan="enterprise")
        db_session.add(platform)
        await db_session.flush()
    product = Product(tenant_id=platform.id, name="SKU product",
                      price_cents=1999, currency="USD", stock=0,
                      safety_stock=5, category_id="cat", active=True)
    db_session.add(product)
    await db_session.flush()
    db_session.add(ProductVariant(
        tenant_id=platform.id, product_id=product.id, sku="SKU-ADMIN-1",
        stock=42, safety_stock=3, active=True))
    await db_session.commit()

    response = await client.get("/v1/platform/products", headers=h)
    assert response.status_code == 200
    row = next(item for item in response.json()["products"]
               if item["id"] == product.id)
    assert row["stock_source"] == "sku"
    assert row["stock"] == 42
    assert row["spu_stock"] == 0
    assert row["active_variant_count"] == 1
    assert row["low_stock"] is False
