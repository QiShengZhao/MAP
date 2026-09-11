"""Real owner-separated SQLite and HTTP service-mesh readiness contracts."""
import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from thor.domain.models import SellerShop, Tenant, User
from thor.platform.infra.service_client import catalog_client
from MAPstore.backend.domain.catalog_models import Product, ProductVariant
from MAPstore.backend.domain.erp_models import ErpCarrier, ErpWebsitePage
from MAPstore.backend.domain.c5_storefront_models import ErpStorefrontPageRelease

pytestmark = pytest.mark.asyncio
PATH = "/v1/erp/opening-readiness"


async def login(client, db, *, kind="merchant"):
    credentials = {"email": "readiness@example.com", "password": "Str0ng!Passw0rd"}
    response = await client.post("/v1/auth/register", json={**credentials, "tenant_name": "Readiness"})
    assert response.status_code in {200, 201}, response.text
    user = await db.scalar(select(User).where(User.email == credentials["email"]))
    from thor.domain.models import TenantMember
    member = await db.scalar(select(TenantMember).where(TenantMember.user_id == user.id))
    tenant = await db.get(Tenant, member.tenant_id)
    tenant.commerce_kind = kind
    await db.commit()
    response = await client.post("/v1/auth/login", json=credentials)
    return tenant, user, {"Authorization": "Bearer " + response.json()["access_token"]}


async def fetch(headers, **params):
    from thor.platform.main import app
    # Public gateway -> formally mounted ERP service -> owner RPCs.
    # No test-only router registration or direct ERP-port bypass.
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://platform") as http:
        return await http.get(PATH, headers=headers, params=params)


def rows(response):
    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
    assert "completion_rate" not in response.json()
    return {x["key"]: x for x in response.json()["items"]}


@pytest.mark.parametrize("kind", ["merchant", "self_operated"])
async def test_empty_readonly_and_identity_boundary(client, db_session, kind):
    tenant, user, headers = await login(client, db_session, kind=kind)
    before = await db_session.scalar(select(func.count()).select_from(SellerShop))
    data = rows(await fetch(headers))
    assert data["identity"]["status"] == "pending"
    assert data["products"]["evidence"] == {"total": 0, "active": 0}
    assert data["shipping"]["status"] == data["publication"]["status"] == "pending"
    assert data["sale_policy"]["status"] == "unknown"
    assert data["aftersales"]["status"] == "pending"
    assert await db_session.scalar(select(func.count()).select_from(SellerShop)) == before
    assert (await fetch(headers, country="invalid")).status_code == 422
    assert (await fetch({})).status_code == 401
    user.is_platform_admin = True
    await db_session.commit()
    # Platform authoritative identity revokes the old merchant JWT immediately.
    assert (await fetch(headers)).status_code == 403


async def test_real_facts_isolated_release_and_destination(client, db_session):
    tenant, _, headers = await login(client, db_session)
    db_session.add_all([
        SellerShop(tenant_id=tenant.id, store_name="Own", store_slug="own-readiness", status="active"),
        Product(id="ready-product", tenant_id=tenant.id, name="Own", price_cents=100, stock=2, active=True),
        Product(tenant_id="other", name="Other", price_cents=100, stock=9, active=True),
        ErpCarrier(tenant_id=tenant.id, name="Manual", code="manual", config='{"countries":["US"]}'),
        ErpCarrier(tenant_id="other", name="Foreign", code="other"),
        ErpWebsitePage(id="current-page", tenant_id=tenant.id, site_id="site", slug="home", title="Home", status="published", storefront_published_revision=2),
        ErpStorefrontPageRelease(tenant_id=tenant.id, page_id="current-page", release_revision=1),
        ErpWebsitePage(id="foreign-page", tenant_id="other", site_id="site", slug="home", title="Foreign", status="published", storefront_published_revision=1),
        ErpStorefrontPageRelease(tenant_id="other", page_id="foreign-page", release_revision=1),
    ])
    await db_session.commit()
    data = rows(await fetch(headers))
    assert data["products"]["evidence"] == {"total": 1, "active": 1}
    assert data["identity"]["status"] == "ready"
    assert data["publication"]["status"] == "pending"  # History is not a live pointer.
    assert data["shipping"]["status"] == "unknown"
    db_session.add(ErpStorefrontPageRelease(tenant_id=tenant.id, page_id="current-page", release_revision=2))
    await db_session.commit()
    data = rows(await fetch(headers, country="US", product_id="ready-product"))
    assert data["publication"]["evidence"] == {"published_pages": 1}
    assert data["sale_policy"]["status"] == "ready"
    assert data["shipping"]["status"] == "ready"
    assert len(data["shipping"]["evidence"]["carriers"]) == 1
    assert rows(await fetch(headers, country="CN"))["shipping"]["status"] == "pending"
    assert rows(await fetch(headers, country="US", product_id="foreign"))["sale_policy"]["status"] == "pending"


async def test_exact_sku_and_source_failure_are_not_success(client, db_session, monkeypatch):
    tenant, _, headers = await login(client, db_session)
    db_session.add(Product(id="sku-parent", tenant_id=tenant.id, name="Variants", price_cents=100, stock=0))
    db_session.add(ProductVariant(id="own-sku", product_id="sku-parent", tenant_id=tenant.id, sku="OWN", stock=2, price_cents=100))
    await db_session.commit()
    assert rows(await fetch(headers, country="US", product_id="sku-parent"))["sale_policy"]["status"] == "unknown"
    assert rows(await fetch(headers, country="US", product_id="sku-parent", variant_id="wrong"))["sale_policy"]["status"] == "pending"
    assert rows(await fetch(headers, country="US", product_id="sku-parent", variant_id="own-sku"))["sale_policy"]["status"] == "ready"

    async def malformed(**kwargs):
        return {"products": {"total": 2}}  # Missing active is not zero.
    monkeypatch.setattr(catalog_client, "product_stats", malformed)
    data = rows(await fetch(headers))
    assert data["products"]["status"] == "error"
    assert data["products"]["evidence"] is None
    assert data["publication"]["status"] == "pending"


async def test_missing_upstreams_empty_shop_and_member_denied(client, db_session, monkeypatch):
    from thor_platform.config import settings
    from thor.platform.infra.service_client import platform_client
    from thor.domain.models import TenantMember
    tenant, user, headers = await login(client, db_session)

    async def no_shop(*args, **kwargs):
        return {"exists": False}
    monkeypatch.setattr(platform_client, "seller_shop_by_tenant", no_shop)
    assert rows(await fetch(headers))["identity"]["status"] == "pending"

    async def wrong_shop(*args, **kwargs):
        return {"exists": True, "tenant_id": "foreign", "status": "active", "store_slug": "foreign"}
    monkeypatch.setattr(platform_client, "seller_shop_by_tenant", wrong_shop)
    assert rows(await fetch(headers))["identity"]["status"] == "error"
    monkeypatch.setattr(settings, "CATALOG_SERVICE_URL", "")

    async def forbidden_fallback(**kwargs):
        pytest.fail("unconfigured Catalog must not call a local fallback")
    monkeypatch.setattr(catalog_client, "product_stats", forbidden_fallback)
    data = rows(await fetch(headers, country="US", product_id="some-product"))
    assert data["products"]["status"] == data["sale_policy"]["status"] == "error"
    member = await db_session.scalar(select(TenantMember).where(TenantMember.user_id == user.id))
    member.role = "member"
    await db_session.commit()
    assert (await fetch(headers)).status_code == 403


async def test_policy_real_cms_publish_scope_and_read_error(client, db_session, monkeypatch):
    tenant, _, headers = await login(client, db_session)
    prefix = "/v1/erp/storefront"
    response = await client.post(prefix + "/sites", headers=headers, json={"code": "policies", "name": "Policies"})
    assert response.status_code == 200, response.text
    site = response.json()["site"]
    response = await client.post(prefix + "/pages", headers=headers, json={"site_id": site["id"], "slug": "returns", "title": "Merchant returns policy", "template": "brand"})
    assert response.status_code == 200, response.text
    path = prefix + "/pages/" + response.json()["page"]["id"]
    assert rows(await fetch(headers))["aftersales"]["status"] == "pending"
    workspace = (await client.get(path + "/workspace", headers=headers)).json()
    response = await client.put(path + "/draft", headers=headers, json={
        "base_revision": workspace["draft"]["revision"], "schema_version": 1, "template": "brand",
        "modules": [{"id": "policy-text", "type": "rich_text", "config": {"text": "Local acceptance policy text"},
                     "visibility": {"enabled": True, "countries": ["US"]}}]})
    assert response.status_code == 200, response.text
    assert rows(await fetch(headers))["aftersales"]["status"] == "pending"
    response = await client.post(path + "/publish", headers=headers, json={
        "draft_revision": response.json()["draft"]["revision"],
        "expected_published_revision": workspace["published_revision"]})
    assert response.status_code == 200, response.text
    assert rows(await fetch(headers))["aftersales"]["status"] == "unknown"
    assert rows(await fetch(headers, country="US"))["aftersales"]["status"] == "ready"
    assert rows(await fetch(headers, country="CN"))["aftersales"]["status"] == "pending"
    # Only the policy-source SELECT fails; other probes must remain truthful.
    from sqlalchemy.ext.asyncio import AsyncSession
    original = AsyncSession.scalar

    async def broken_site_read(self, statement, *args, **kwargs):
        if "erp_website_sites" in str(statement):
            raise RuntimeError("isolated injected owner read outage")
        return await original(self, statement, *args, **kwargs)
    monkeypatch.setattr(AsyncSession, "scalar", broken_site_read)
    assert rows(await fetch(headers))["aftersales"]["status"] == "error"
