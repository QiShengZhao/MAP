"""T10 preview token security against a disposable PostgreSQL schema."""
import os
import uuid
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.c5_storefront_models import (
    ErpStorefrontPageDraft, ErpStorefrontPreview,
)
from MAPstore.backend.domain.erp_models import ErpWebsitePage, ErpWebsiteSite
from MAPstore.services.shop_erp import storefront_publishing as service


pytestmark = pytest.mark.asyncio


@pytest.fixture
async def preview_pg():
    raw_url = os.getenv("COMMERCE_RECEIPT_TEST_URL")
    if not raw_url:
        pytest.skip("set COMMERCE_RECEIPT_TEST_URL to an isolated local PostgreSQL")
    url = make_url(raw_url).set(drivername="postgresql+asyncpg")
    if url.host not in {"127.0.0.1", "localhost"} or url.database != "postgres":
        raise ValueError("T10 preview PG tests require local PostgreSQL postgres")
    schema = "storefront_preview_" + uuid.uuid4().hex
    admin = create_async_engine(url)
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": schema + ",public"}})
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        async with engine.begin() as conn:
            for model in (ErpWebsiteSite, ErpWebsitePage, ErpStorefrontPageDraft,
                          ErpStorefrontPreview):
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


async def _draft(session, tenant: str, title: str):
    async with session() as db:
        site = await service.create_site(db, tenant_id=tenant, code="main",
                                         name=f"{tenant} site")
        page = await service.create_page(db, tenant_id=tenant, site_id=site["id"],
                                         slug="home", title=f"{tenant} home")
        draft = await service.save_draft(
            db, tenant_id=tenant, page_id=page["id"], base_revision=0,
            schema_version=1, template="product_grid", modules=_modules(title),
            context="merchant", actor_id=f"{tenant}-operator")
        await db.commit()
        return page["id"], draft["revision"]


async def test_preview_is_snapshot_bound_expiring_revocable_and_tenant_scoped(preview_pg):
    page_a, revision_a = await _draft(preview_pg, "tenant-a", "A draft v1")
    page_b, revision_b = await _draft(preview_pg, "tenant-b", "B draft v1")

    async with preview_pg() as db:
        preview_a = await service.create_preview(
            db, tenant_id="tenant-a", page_id=page_a, draft_revision=revision_a,
            context="merchant", actor_id="tenant-a-operator", ttl_seconds=60)
        preview_b = await service.create_preview(
            db, tenant_id="tenant-b", page_id=page_b, draft_revision=revision_b,
            context="merchant", actor_id="tenant-b-operator", ttl_seconds=60)
        await db.commit()

    assert len(preview_a["token"]) >= 40
    async with preview_pg() as db:
        row = await db.scalar(select(ErpStorefrontPreview).where(
            ErpStorefrontPreview.id == preview_a["preview_id"]))
        assert row.tenant_id == "tenant-a" and row.page_id == page_a
        assert preview_a["token"] not in row.token_hash
        resolved = await service.resolve_preview(db, token=preview_a["token"])
        assert resolved["tenant_id"] == "tenant-a"
        assert resolved["page_id"] == page_a
        assert resolved["source_revision"] == revision_a
        assert resolved["modules"][0]["config"]["title"] == "A draft v1"

    async with preview_pg() as db:
        await service.save_draft(
            db, tenant_id="tenant-a", page_id=page_a, base_revision=revision_a,
            schema_version=1, template="product_grid", modules=_modules("A draft v2"),
            context="merchant", actor_id="tenant-a-operator")
        await db.commit()
    async with preview_pg() as db:
        frozen = await service.resolve_preview(db, token=preview_a["token"])
        assert frozen["source_revision"] == revision_a
        assert frozen["modules"][0]["config"]["title"] == "A draft v1"

    async with preview_pg() as db:
        with pytest.raises(HTTPException) as wrong_owner:
            await service.revoke_preview(db, tenant_id="tenant-b", page_id=page_b,
                                         preview_id=preview_a["preview_id"])
        assert wrong_owner.value.status_code == 404
        await service.revoke_preview(db, tenant_id="tenant-a", page_id=page_a,
                                      preview_id=preview_a["preview_id"])
        await db.commit()
    async with preview_pg() as db:
        with pytest.raises(HTTPException) as revoked:
            await service.resolve_preview(db, token=preview_a["token"])
        assert revoked.value.status_code == 404
        assert (await service.resolve_preview(db, token=preview_b["token"]))["tenant_id"] == "tenant-b"

    async with preview_pg() as db:
        expiring = await service.create_preview(
            db, tenant_id="tenant-a", page_id=page_a, draft_revision=revision_a + 1,
            context="merchant", actor_id="tenant-a-operator", ttl_seconds=60)
        row = await db.scalar(select(ErpStorefrontPreview).where(
            ErpStorefrontPreview.id == expiring["preview_id"]))
        row.expires_at = service._utcnow() - timedelta(seconds=1)
        await db.commit()
    async with preview_pg() as db:
        with pytest.raises(HTTPException) as expired:
            await service.resolve_preview(db, token=expiring["token"])
        assert expired.value.status_code == 404
