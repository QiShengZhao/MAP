"""Platform taxonomy mapping is explicit, platform-owned, and pagination-safe."""

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, select

from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant, TenantMember, User
from thor.core.db_bindings import CATALOG, TABLE_DB, tables_of
from MAPstore.backend.domain.catalog_models import PlatformCategoryMapping, ShopCategory
from test_shop_catalog import _register
from test_shop_marketplace import _seed


pytestmark = pytest.mark.asyncio


async def _platform_admin(client, db_session):
    _, headers = await _register(client, "platform-category@example.com", "platform-category")
    platform = Tenant(name="Platform", slug=PLATFORM_TENANT_SLUG, plan="enterprise")
    db_session.add(platform)
    await db_session.flush()
    user = await db_session.scalar(select(User).where(User.email == "platform-category@example.com"))
    membership = await db_session.scalar(select(TenantMember).where(
        TenantMember.user_id == user.id))
    membership.tenant_id = platform.id
    user.is_platform_admin = True
    await db_session.commit()
    login = await client.post("/v1/auth/login", json={
        "email": "platform-category@example.com", "password": "Str0ng!Passw0rd",
    })
    return platform, {"Authorization": f"Bearer {login.json()['access_token']}"}, headers


async def test_platform_category_mapping_is_explicit_authorized_and_precedes_pagination(
        client, db_session):
    products = await _seed(db_session)
    platform, admin, merchant = await _platform_admin(client, db_session)
    platform_category = ShopCategory(tenant_id=platform.id, slug="keyboards", name="Keyboards")
    alpha_category = ShopCategory(tenant_id=products["alpha"].tenant_id,
                                  slug="merchant-alpha", name="Alpha local name")
    alpha_alt_category = ShopCategory(tenant_id=products["alpha"].tenant_id,
                                      slug="merchant-alpha-alt", name="Alpha alternate name")
    beta_category = ShopCategory(tenant_id=products["beta"].tenant_id,
                                 slug="merchant-beta", name="Beta local name")
    db_session.add_all([platform_category, alpha_category, alpha_alt_category, beta_category])
    await db_session.flush()
    products["alpha"].category_id = alpha_alt_category.id
    products["beta"].category_id = beta_category.id
    await db_session.commit()

    base = "/v1/shop/marketplace/platform-category-mappings"
    alpha_payload = {"platform_category_id": platform_category.id,
                     "merchant_shop": "alpha", "merchant_category_id": alpha_category.id}
    assert (await client.put(base, headers=merchant, json=alpha_payload)).status_code == 403
    cross_tenant = {**alpha_payload, "merchant_category_id": beta_category.id}
    assert (await client.put(base, headers=admin, json=cross_tenant)).status_code == 404
    alpha = await client.put(base, headers=admin, json=alpha_payload)
    assert alpha.status_code == 200, alpha.text
    alpha_update = await client.put(base, headers=admin, json={
        **alpha_payload, "merchant_category_id": alpha_alt_category.id,
    })
    assert alpha_update.status_code == 200, alpha_update.text
    assert alpha_update.json()["id"] == alpha.json()["id"]
    beta = await client.put(base, headers=admin, json={
        "platform_category_id": platform_category.id,
        "merchant_shop": "beta", "merchant_category_id": beta_category.id,
    })
    assert beta.status_code == 200, beta.text

    listed = await client.get(base, headers=admin, params={"platform_category_id": platform_category.id})
    assert listed.status_code == 200, listed.text
    assert listed.json()["total"] == 2
    assert {row["merchant_category_id"] for row in listed.json()["mappings"]} == {
        alpha_alt_category.id, beta_category.id,
    }

    seen = set()
    for page in (1, 2):
        response = await client.get("/v1/shop/marketplace/products", params={
            "platform_category_id": platform_category.id, "page": page,
            "page_size": 1, "sort": "price_asc",
        })
        assert response.status_code == 200, response.text
        assert response.json()["total"] == 2
        seen.add(response.json()["products"][0]["id"])
    assert seen == {products["alpha"].id, products["beta"].id}

    legacy = await client.get("/v1/shop/marketplace/products", params={
        "category": alpha_alt_category.id,
    })
    assert legacy.status_code == 200, legacy.text
    assert legacy.json()["total"] == 1
    assert legacy.json()["products"][0]["id"] == products["alpha"].id
    deleted = await client.delete(f"{base}/{alpha.json()['id']}", headers=admin)
    assert deleted.status_code == 200, deleted.text
    after_delete = await client.get(base, headers=admin,
                                    params={"platform_category_id": platform_category.id})
    assert after_delete.status_code == 200, after_delete.text
    assert after_delete.json()["total"] == 1
    assert after_delete.json()["mappings"] == [beta.json()]
    repeated = await client.delete(f"{base}/{alpha.json()['id']}", headers=admin)
    assert repeated.status_code == 404, repeated.text


async def test_platform_category_mapping_migration_is_catalog_registered():
    """0199 is locally reversible and visible to Catalog split bootstrap."""
    assert TABLE_DB[PlatformCategoryMapping.__tablename__] == CATALOG
    assert PlatformCategoryMapping.__tablename__ in tables_of(CATALOG)

    path = Path(__file__).resolve().parents[3] / "integration/legacy/thor_alembic_versions/20260911_0199_platform_category_mappings.py"
    spec = importlib.util.spec_from_file_location("platform_category_mapping_migration", path)
    migration = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(migration)
    assert migration.revision == "0199"
    assert migration.down_revision == "0198"

    engine = create_engine("sqlite://")
    with engine.begin() as conn:
        with Operations.context(MigrationContext.configure(conn)):
            migration.upgrade()
        inspector = inspect(conn)
        table = PlatformCategoryMapping.__tablename__
        assert inspector.has_table(table)
        assert {column["name"] for column in inspector.get_columns(table)} >= {
            "tenant_id", "platform_category_id", "merchant_tenant_id",
            "merchant_category_id", "created_by",
        }
        assert "ix_platform_category_mapping_lookup" in {
            index["name"] for index in inspector.get_indexes(table)
        }
        with Operations.context(MigrationContext.configure(conn)):
            migration.downgrade()
        assert not inspect(conn).has_table(table)
    engine.dispose()
