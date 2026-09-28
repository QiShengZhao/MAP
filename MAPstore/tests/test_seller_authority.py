"""Seller state belongs to Commerce Catalog and is audited atomically."""
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine


@pytest.fixture
async def catalog_db():
    from MAPstore.backend.domain.seller_models import SellerShop, SellerShopEvent
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(lambda conn: SellerShop.__table__.create(conn))
        await connection.run_sync(lambda conn: SellerShopEvent.__table__.create(conn))
    async with async_sessionmaker(engine, expire_on_commit=False)() as db:
        yield db
    await engine.dispose()


def test_seller_shop_is_catalog_owned():
    from MAPstore.backend.domain.seller_models import SellerShop, SellerShopEvent
    from MAPstore.core.db_base import Base
    from MAPstore.core.db_bindings import TABLE_DB
    assert SellerShop.metadata is Base.metadata
    assert TABLE_DB[SellerShop.__tablename__] == "catalog"
    assert TABLE_DB[SellerShopEvent.__tablename__] == "catalog"


async def test_application_cannot_activate_itself_and_commits_audit(catalog_db):
    from MAPstore.services.shop_catalog import sellers
    from MAPstore.backend.domain.seller_models import SellerShopEvent
    authority = AsyncMock()
    authority.tenant_brief.return_value = {"exists": True, "id": "merchant-1",
                                           "commerce_kind": "merchant"}
    authority.erp_identity.return_value = {"role": "owner", "store_access": True}
    result = await sellers.apply_shop(catalog_db, tenant_id="merchant-1",
        actor_id="operator-1", store_name="Merchant One", store_slug="merchant-one",
        identity=authority)
    await catalog_db.commit()
    assert result["status"] == "apply"
    events = (await catalog_db.scalars(select(SellerShopEvent))).all()
    assert len(events) == 1
    assert events[0].actor_id == "operator-1"
    assert events[0].after["status"] == "apply"
    assert "password" not in events[0].after


async def test_moderation_state_machine_and_stale_version(catalog_db):
    from MAPstore.services.shop_catalog import sellers
    from MAPstore.backend.domain.seller_models import SellerShop, SellerShopEvent
    shop = SellerShop(tenant_id="merchant-1", store_name="One", store_slug="one")
    catalog_db.add(shop)
    await catalog_db.commit()
    result = await sellers.moderate_shop(catalog_db, "merchant-1", "approve",
                                         actor_id="manager", expected_version=1)
    await catalog_db.commit()
    assert result["status"] == "active" and result["version"] == 2
    with pytest.raises(HTTPException) as error:
        await sellers.moderate_shop(catalog_db, "merchant-1", "suspend",
                                    actor_id="manager", expected_version=1)
    assert error.value.status_code == 409
    assert len((await catalog_db.scalars(select(SellerShopEvent))).all()) == 1
    await sellers.moderate_shop(catalog_db, "merchant-1", "suspend", actor_id="manager")
    await catalog_db.commit()
    assert shop.status == "suspended"
    await sellers.moderate_shop(catalog_db, "merchant-1", "resume", actor_id="manager")
    await catalog_db.commit()
    assert shop.status == "active"


async def test_shop_mutation_and_event_rollback_together(catalog_db):
    from MAPstore.services.shop_catalog import sellers
    from MAPstore.backend.domain.seller_models import SellerShop, SellerShopEvent
    catalog_db.add(SellerShop(tenant_id="merchant-1", store_name="One", store_slug="one"))
    await catalog_db.commit()
    await sellers.moderate_shop(catalog_db, "merchant-1", "approve", actor_id="manager")
    await catalog_db.rollback()
    assert (await catalog_db.scalar(select(SellerShop.status))) == "apply"
    assert (await catalog_db.scalars(select(SellerShopEvent))).all() == []


async def test_disabled_or_nonoperator_cannot_apply(catalog_db):
    from MAPstore.services.shop_catalog import sellers
    authority = AsyncMock()
    authority.tenant_brief.return_value = {"exists": True, "commerce_kind": "merchant"}
    authority.erp_identity.return_value = {"role": "member", "store_access": True}
    with pytest.raises(HTTPException) as error:
        await sellers.apply_shop(catalog_db, tenant_id="merchant-1", actor_id="member",
            store_name="Not Allowed", store_slug="not-allowed", identity=authority)
    assert error.value.status_code == 403


async def test_self_store_cannot_be_suspended_or_charged(catalog_db):
    from MAPstore.services.shop_catalog import sellers
    from MAPstore.backend.domain.seller_models import SellerShop
    catalog_db.add(SellerShop(tenant_id="self-1", store_name="Self", store_slug="platform",
                             status="active", commerce_kind="self_operated"))
    await catalog_db.commit()
    with pytest.raises(HTTPException) as error:
        await sellers.moderate_shop(catalog_db, "self-1", "suspend", actor_id="manager")
    assert error.value.status_code == 409
    with pytest.raises(HTTPException) as error:
        await sellers.update_shop(catalog_db, "self-1", {"commission_rate_bps": 100},
                                   actor_id="manager")
    assert error.value.status_code == 409


def test_seller_patch_requires_a_real_integer_not_boolean():
    from pydantic import ValidationError
    from MAPstore.services.shop_catalog.seller_api import PatchIn
    with pytest.raises(ValidationError):
        PatchIn(commission_rate_bps=True)


async def test_catalog_manager_shop_list_preserves_filters_pagination_and_contact(catalog_db):
    from MAPstore.backend.domain.seller_models import SellerShop
    from MAPstore.services.shop_catalog.seller_api import list_shops
    catalog_db.add_all([SellerShop(tenant_id=f"merchant-{i}", store_name=f"Store {i}",
        store_slug=f"store-{i}", contact_email=f"store{i}@example.test") for i in range(3)])
    await catalog_db.commit()
    result = await list_shops(page=2, page_size=1, keyword="Store", _manager={}, db=catalog_db)
    assert result["total"] == 3 and result["page"] == 2 and result["page_size"] == 1
    assert len(result["shops"]) == 1
    assert result["shops"][0]["contact_email"].endswith("@example.test")
    assert (await list_shops(page=1, page_size=10, keyword="not-found", _manager={}, db=catalog_db))["shops"] == []


async def test_invalid_actor_does_not_leave_a_dirty_shop_that_can_be_committed(catalog_db):
    from MAPstore.services.shop_catalog import sellers
    from MAPstore.backend.domain.seller_models import SellerShop, SellerShopEvent
    catalog_db.add(SellerShop(tenant_id="merchant-1", store_name="One", store_slug="one"))
    await catalog_db.commit()
    with pytest.raises(HTTPException):
        await sellers.moderate_shop(catalog_db, "merchant-1", "approve", actor_id="")
    await catalog_db.commit()
    assert await catalog_db.scalar(select(SellerShop.status)) == "apply"
    assert (await catalog_db.scalars(select(SellerShopEvent))).all() == []


async def test_additional_identity_owned_self_store_can_be_provisioned_idempotently(catalog_db):
    from MAPstore.services.shop_catalog import sellers
    from MAPstore.backend.domain.seller_models import SellerShopEvent
    identity = AsyncMock()
    identity.platform_tenant_id.return_value = "canonical"
    identity.tenant_brief.return_value = {"exists": True, "id": "self-2", "name": "Second self store",
                                        "slug": "second-self", "commerce_kind": "self_operated"}
    first = await sellers.ensure_self_shop(catalog_db, tenant_id="self-2", identity=identity)
    await catalog_db.commit()
    second = await sellers.ensure_self_shop(catalog_db, tenant_id="self-2", identity=identity)
    await catalog_db.commit()
    assert first["id"] == second["id"]
    assert first["status"] == "active" and first["store_slug"] == "second-self"
    assert first["commission_rate_bps"] == 0 and first["commerce_kind"] == "self_operated"
    assert len((await catalog_db.scalars(select(SellerShopEvent))).all()) == 1


async def test_admin_ensure_self_reports_slug_collision_as_conflict(catalog_db, monkeypatch):
    from fastapi import FastAPI
    import httpx
    from MAPstore.services.shop_catalog import seller_api
    from MAPstore.backend.domain.seller_models import SellerShop, SellerShopEvent
    from MAPstore.runtime import identity_client
    authority = AsyncMock()
    authority.platform_tenant_id.return_value = "canonical"
    authority.tenant_brief.return_value = {"exists": True, "id": "self-2", "name": "Second self store",
                                        "slug": "second-self", "commerce_kind": "self_operated"}
    monkeypatch.setattr(identity_client, "commerce_identity_owner_client", authority)
    catalog_db.add(SellerShop(tenant_id="merchant-1", store_name="Merchant", store_slug="second-self"))
    await catalog_db.commit()
    app = FastAPI()
    app.include_router(seller_api.admin_router)

    async def db():
        yield catalog_db

    async def actor():
        return {"user_id": "manager"}

    app.dependency_overrides[seller_api.get_db] = db
    app.dependency_overrides[seller_api.manager] = actor
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app, raise_app_exceptions=False),
                                 base_url="http://catalog") as client:
        response = await client.post("/internal/platform-admin/shops/self-2/ensure-self")
    assert response.status_code == 409, response.text
    assert await catalog_db.scalar(select(SellerShop.tenant_id)) == "merchant-1"
    assert not (await catalog_db.scalars(select(SellerShopEvent))).all()
