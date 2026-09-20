"""T10 PostgreSQL read consistency for published storefront releases.

Set COMMERCE_RECEIPT_TEST_URL to the disposable local PostgreSQL database.
Every test creates and drops one random schema and uses no shared fixtures.
"""
import asyncio
import os
import uuid
from contextlib import asynccontextmanager

import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.c5_storefront_models import (
    ErpStorefrontPageDraft, ErpStorefrontPageRelease,
)
from MAPstore.backend.domain.erp_models import ErpWebsitePage, ErpWebsiteSite
from MAPstore.services.shop_erp import storefront_publishing as service


pytestmark = pytest.mark.asyncio


@pytest.fixture
async def storefront_pg():
    raw_url = os.getenv("COMMERCE_RECEIPT_TEST_URL")
    if not raw_url:
        pytest.skip("set COMMERCE_RECEIPT_TEST_URL to an isolated local PostgreSQL")
    url = make_url(raw_url).set(drivername="postgresql+asyncpg")
    if url.host not in {"127.0.0.1", "localhost"} or url.database != "postgres":
        raise ValueError("T10 storefront PG tests require local PostgreSQL postgres")
    schema = "storefront_read_" + uuid.uuid4().hex
    admin = create_async_engine(url)
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": schema + ",public"}})
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        async with engine.begin() as conn:
            for model in (ErpWebsiteSite, ErpWebsitePage, ErpStorefrontPageDraft,
                          ErpStorefrontPageRelease):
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


def _modules(title: str) -> list[dict]:
    return [{"id": "hero", "type": "hero", "config": {"title": title},
             "visibility": {"enabled": True, "countries": []}}]


async def _create_published(session, tenant: str, title: str):
    async with session() as db:
        site = await service.create_site(db, tenant_id=tenant, code="main", name=f"{tenant} site")
        page = await service.create_page(db, tenant_id=tenant, site_id=site["id"],
                                         slug="home", title=f"{tenant} home")
        draft = await service.save_draft(
            db, tenant_id=tenant, page_id=page["id"], base_revision=0,
            schema_version=1, template="product_grid", modules=_modules(title),
            context="merchant", actor_id=f"{tenant}-operator")
        published = await service.publish_draft(
            db, tenant_id=tenant, page_id=page["id"], draft_revision=draft["revision"],
            expected_published_revision=0, context="merchant",
            actor_id=f"{tenant}-operator")
        await db.commit()
        return site["id"], page["id"], published["published_revision"]


async def _read(session, tenant: str, site_id: str):
    async with session() as db:
        page, release = await service.published_page_snapshot(
            db, tenant_id=tenant, site_id=site_id, slug="home")
        assert release is not None
        return (page.storefront_published_revision, release.release_revision,
                release.modules[0]["config"]["title"], release.kind)


async def test_postgres_published_reads_are_atomic_isolated_and_restore_is_new_release(storefront_pg):
    site_a, page_a, first_a = await _create_published(storefront_pg, "tenant-a", "A version one")
    site_b, page_b, first_b = await _create_published(storefront_pg, "tenant-b", "B version one")
    assert first_a == first_b == 1

    async with storefront_pg() as db:
        draft_a = await service.save_draft(
            db, tenant_id="tenant-a", page_id=page_a, base_revision=1,
            schema_version=1, template="product_grid", modules=_modules("A version two"),
            context="merchant", actor_id="tenant-a-writer")
        await db.commit()

    async def publish_a():
        await asyncio.sleep(0.02)
        async with storefront_pg() as db:
            result = await service.publish_draft(
                db, tenant_id="tenant-a", page_id=page_a,
                draft_revision=draft_a["revision"], expected_published_revision=1,
                context="merchant", actor_id="tenant-a-writer")
            await db.commit()
            return result

    async def read_a():
        return [await _read(storefront_pg, "tenant-a", site_a) for _ in range(5)]

    async def read_b():
        return [await _read(storefront_pg, "tenant-b", site_b) for _ in range(5)]

    published, *reads = await asyncio.gather(publish_a(), *(read_a() for _ in range(8)), read_b())
    assert published["published_revision"] == 2
    a_reads = [item for group in reads[:-1] for item in group]
    b_reads = reads[-1]
    assert all(pointer == release and (pointer, title) in {
        (1, "A version one"), (2, "A version two")} for pointer, release, title, _ in a_reads)
    assert all(pointer == release == 1 and title == "B version one" and kind == "publish"
               for pointer, release, title, kind in b_reads)

    async with storefront_pg() as db:
        restored = await service.restore_release(
            db, tenant_id="tenant-a", page_id=page_a, release_revision=1,
            expected_published_revision=2, actor_id="tenant-a-restorer")
        await db.commit()
    assert restored["published_revision"] == 3
    restored_read = await _read(storefront_pg, "tenant-a", site_a)
    assert restored_read == (3, 3, "A version one", "restore")
    assert await _read(storefront_pg, "tenant-b", site_b) == (1, 1, "B version one", "publish")

    async with storefront_pg() as db:
        release = await db.scalar(select(ErpStorefrontPageRelease).where(
            ErpStorefrontPageRelease.tenant_id == "tenant-a",
            ErpStorefrontPageRelease.page_id == page_a,
            ErpStorefrontPageRelease.release_revision == 3))
        await db.delete(release)
        await db.commit()
    with pytest.raises(HTTPException) as broken:
        await _read(storefront_pg, "tenant-a", site_a)
    assert broken.value.status_code == 503


async def test_postgres_stale_restore_has_no_pointer_or_release_side_effect(storefront_pg):
    _, page_a, _ = await _create_published(storefront_pg, "tenant-a", "A version one")
    async with storefront_pg() as db:
        draft = await service.save_draft(
            db, tenant_id="tenant-a", page_id=page_a, base_revision=1,
            schema_version=1, template="product_grid", modules=_modules("A version two"),
            context="merchant", actor_id="tenant-a-writer")
        await service.publish_draft(
            db, tenant_id="tenant-a", page_id=page_a, draft_revision=draft["revision"],
            expected_published_revision=1, context="merchant", actor_id="tenant-a-writer")
        await db.commit()

    async with storefront_pg() as db:
        with pytest.raises(HTTPException) as stale:
            await service.restore_release(
                db, tenant_id="tenant-a", page_id=page_a, release_revision=1,
                expected_published_revision=1, actor_id="stale-restorer")
        assert stale.value.status_code == 409
        await db.rollback()
        page = await db.scalar(select(ErpWebsitePage).where(ErpWebsitePage.id == page_a))
        releases = await db.scalar(select(func.count()).select_from(ErpStorefrontPageRelease).where(
            ErpStorefrontPageRelease.tenant_id == "tenant-a", ErpStorefrontPageRelease.page_id == page_a))
        assert page.storefront_published_revision == 2
        assert releases == 2
