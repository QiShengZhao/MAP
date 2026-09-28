"""T10 publish/schedule release gate against a disposable PostgreSQL schema."""
import asyncio
import os
import uuid
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.c5_storefront_models import (
    ErpStorefrontPageDraft, ErpStorefrontPageRelease,
    ErpStorefrontPublicationSchedule,
)
from MAPstore.backend.domain.catalog_models import ShopCategory
from MAPstore.backend.domain.erp_models import ErpWebsitePage, ErpWebsiteSite
from MAPstore.services.shop_erp import storefront_publishing as service


pytestmark = pytest.mark.asyncio


@pytest.fixture
async def publish_gate_pg():
    raw_url = os.getenv("COMMERCE_RECEIPT_TEST_URL")
    if not raw_url:
        pytest.skip("set COMMERCE_RECEIPT_TEST_URL to an isolated local PostgreSQL")
    url = make_url(raw_url).set(drivername="postgresql+asyncpg")
    if url.host not in {"127.0.0.1", "localhost"} or url.database != "postgres":
        raise ValueError("T10 publish gate tests require local PostgreSQL postgres")
    schema = "storefront_gate_" + uuid.uuid4().hex
    admin = create_async_engine(url)
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": schema + ",public"}})
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        async with engine.begin() as conn:
            for model in (ErpWebsiteSite, ErpWebsitePage, ErpStorefrontPageDraft,
                          ErpStorefrontPageRelease, ErpStorefrontPublicationSchedule,
                          ShopCategory):
                await conn.run_sync(model.__table__.create)
        factory = async_sessionmaker(engine, expire_on_commit=False)

        @asynccontextmanager
        async def session():
            async with factory() as db:
                try:
                    yield db
                finally:
                    await db.rollback()

        yield session
    finally:
        await engine.dispose()
        async with admin.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
        await admin.dispose()


def _hero(title: str, image_url: str = "") -> list[dict]:
    config = {"title": title}
    if image_url:
        config["image_url"] = image_url
    return [{"id": "hero", "type": "hero", "config": config,
             "visibility": {"enabled": True, "countries": []}}]


def _collection(category_id: str) -> list[dict]:
    return [{"id": "collection", "type": "collection",
             "config": {"title": "Products", "category_id": category_id, "limit": 8},
             "visibility": {"enabled": True, "countries": []}}]


async def _setup(session):
    async with session() as db:
        site = await service.create_site(db, tenant_id="tenant-a", code="main",
                                         name="Tenant A storefront")
        site_row = await db.get(ErpWebsiteSite, site["id"])
        site_row.locales = ["en"]
        site_row.currencies = ["USD"]
        page = await service.create_page(db, tenant_id="tenant-a", site_id=site["id"],
                                         slug="home", title="Tenant A home")
        category_a = ShopCategory(tenant_id="tenant-a", slug="a", name="A", active=True)
        category_b = ShopCategory(tenant_id="tenant-b", slug="b", name="B", active=True)
        db.add_all([category_a, category_b])
        await db.flush()
        draft = await service.save_draft(
            db, tenant_id="tenant-a", page_id=page["id"], base_revision=0,
            schema_version=1, template="product_grid", modules=_collection(category_a.id),
            context="merchant", actor_id="writer-a")
        await db.commit()
        return page["id"], site["id"], category_a.id, category_b.id, draft["revision"]


async def _counts(db, page_id: str) -> tuple[int, int]:
    releases = await db.scalar(select(func.count()).select_from(ErpStorefrontPageRelease).where(
        ErpStorefrontPageRelease.page_id == page_id))
    schedules = await db.scalar(select(func.count()).select_from(ErpStorefrontPublicationSchedule).where(
        ErpStorefrontPublicationSchedule.page_id == page_id))
    return int(releases or 0), int(schedules or 0)


async def test_publish_and_schedule_gate_are_fail_closed_and_revision_safe(publish_gate_pg):
    page_id, site_id, category_a, category_b, revision = await _setup(publish_gate_pg)

    async with publish_gate_pg() as db:
        site = await db.get(ErpWebsiteSite, site_id)
        site.currencies = []
        page = await db.get(ErpWebsitePage, page_id)
        with pytest.raises(HTTPException) as missing_market:
            await service.publish_draft(
                db, tenant_id="tenant-a", page_id=page_id, draft_revision=revision,
                expected_published_revision=0, context="merchant", actor_id="writer-a",
                catalog_db=db)
        assert missing_market.value.status_code == 422
        assert missing_market.value.detail["code"] == "market_config_missing"
        assert (await _counts(db, page_id)) == (0, 0)
        assert page.storefront_published_revision == 0
        site.currencies = ["USD"]
        draft = await db.scalar(select(ErpStorefrontPageDraft).where(
            ErpStorefrontPageDraft.page_id == page_id))
        draft.schema_version = 99
        with pytest.raises(HTTPException) as bad_schema:
            await service.publish_draft(
                db, tenant_id="tenant-a", page_id=page_id, draft_revision=revision,
                expected_published_revision=0, context="merchant", actor_id="writer-a",
                catalog_db=db)
        assert bad_schema.value.detail["code"] == "invalid_layout"
        assert (await _counts(db, page_id)) == (0, 0)
        draft.schema_version = 1
        draft.modules = _hero("bad asset", "javascript:alert(1)")
        with pytest.raises(HTTPException) as bad_asset:
            await service.publish_draft(
                db, tenant_id="tenant-a", page_id=page_id, draft_revision=revision,
                expected_published_revision=0, context="merchant", actor_id="writer-a",
                catalog_db=db)
        assert bad_asset.value.detail["code"] == "invalid_resource_url"
        assert bad_asset.value.detail["path"] == "hero.image_url"
        assert (await _counts(db, page_id)) == (0, 0)
        draft.modules = _collection(category_b)
        with pytest.raises(HTTPException) as cross_tenant:
            await service.publish_draft(
                db, tenant_id="tenant-a", page_id=page_id, draft_revision=revision,
                expected_published_revision=0, context="merchant", actor_id="writer-a",
                catalog_db=db)
        assert cross_tenant.value.detail["code"] == "cross_tenant_binding"
        assert cross_tenant.value.detail["path"] == "modules[].config.category_id"
        assert (await _counts(db, page_id)) == (0, 0)
        draft.modules = _collection(category_a)
        legal = await service.publish_draft(
            db, tenant_id="tenant-a", page_id=page_id, draft_revision=revision,
            expected_published_revision=0, context="merchant", actor_id="writer-a",
            catalog_db=db)
        await db.commit()
        assert legal["published_revision"] == 1

    async with publish_gate_pg() as db:
        release = await db.scalar(select(ErpStorefrontPageRelease).where(
            ErpStorefrontPageRelease.page_id == page_id,
            ErpStorefrontPageRelease.release_revision == 1))
        release.schema_version = 99
        await db.commit()
    async with publish_gate_pg() as db:
        page = await db.get(ErpWebsitePage, page_id)
        with pytest.raises(HTTPException) as scheduled_bad:
            await service.schedule_release(
                db, tenant_id="tenant-a", page_id=page_id, release_revision=1,
                expected_published_revision=1, publish_at=service._utcnow() + timedelta(minutes=5),
                actor_id="writer-a", context="merchant", catalog_db=db)
        assert scheduled_bad.value.detail["code"] == "invalid_layout"
        assert (await _counts(db, page_id)) == (1, 0)
        assert page.storefront_published_revision == 1
        release = await db.scalar(select(ErpStorefrontPageRelease).where(
            ErpStorefrontPageRelease.page_id == page_id,
            ErpStorefrontPageRelease.release_revision == 1))
        release.schema_version = 1
        scheduled = await service.schedule_release(
            db, tenant_id="tenant-a", page_id=page_id, release_revision=1,
            expected_published_revision=1, publish_at=service._utcnow() + timedelta(minutes=5),
            actor_id="writer-a", context="merchant", catalog_db=db)
        await db.commit()
        assert scheduled["release_revision"] == 1
        assert page.storefront_published_revision == 1

    async with publish_gate_pg() as db:
        draft = await db.scalar(select(ErpStorefrontPageDraft).where(
            ErpStorefrontPageDraft.page_id == page_id))
        draft.revision = 2
        draft.modules = _hero("concurrent v2")
        page = await db.get(ErpWebsitePage, page_id)
        page.storefront_draft_revision = 2
        await db.commit()

    async def attempt():
        async with publish_gate_pg() as db:
            try:
                result = await service.publish_draft(
                    db, tenant_id="tenant-a", page_id=page_id, draft_revision=2,
                    expected_published_revision=1, context="merchant", actor_id="writer-a",
                    catalog_db=db)
                await db.commit()
                return ("ok", result["published_revision"])
            except HTTPException as exc:
                await db.rollback()
                return ("blocked", exc.status_code, exc.detail["code"])

    outcomes = await asyncio.gather(attempt(), attempt())
    assert sorted(outcome[0] for outcome in outcomes) == ["blocked", "ok"]
    assert next(outcome for outcome in outcomes if outcome[0] == "blocked")[2] == "revision_conflict"
    async with publish_gate_pg() as db:
        page = await db.get(ErpWebsitePage, page_id)
        assert page.storefront_published_revision == 2
        assert (await _counts(db, page_id)) == (2, 1)
