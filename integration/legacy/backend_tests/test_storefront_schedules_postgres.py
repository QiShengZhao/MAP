"""Real PostgreSQL concurrency regressions for storefront publication schedules.

Set COMMERCE_RECEIPT_TEST_URL to a local disposable PostgreSQL ``postgres``
database. Every test creates and drops only its own randomly named schema.
"""
import asyncio
import importlib.util
import os
import uuid
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.c5_storefront_models import (
    ErpStorefrontPageDraft,
    ErpStorefrontPageRelease,
    ErpStorefrontPublicationSchedule,
)
from MAPstore.backend.domain.erp_models import ErpWebsitePage, ErpWebsiteSite
from MAPstore.services.shop_erp import storefront_publishing as service


def _migration(name):
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
async def storefront_pg():
    raw_url = os.getenv("COMMERCE_RECEIPT_TEST_URL")
    if not raw_url:
        pytest.skip("set COMMERCE_RECEIPT_TEST_URL to an isolated local PostgreSQL")
    url = make_url(raw_url).set(drivername="postgresql+asyncpg")
    if url.host not in {"127.0.0.1", "localhost"} or url.database != "postgres":
        raise ValueError("storefront PG tests require a local PostgreSQL postgres database")
    schema = "storefront_schedule_" + uuid.uuid4().hex
    admin = create_async_engine(url)
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": schema + ",public"}})
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        async with engine.begin() as conn:
            for model in (ErpWebsiteSite, ErpWebsitePage, ErpStorefrontPageDraft,
                          ErpStorefrontPageRelease, ErpStorefrontPublicationSchedule):
                await conn.run_sync(model.__table__.create)

            def replay_additive_migrations(sync_conn):
                with Operations.context(MigrationContext.configure(sync_conn)):
                    for migration in (
                        _migration("20260910_0193_storefront_publication.py"),
                        _migration("20260910_0196_storefront_schedule_cancellation.py"),
                        _migration("20260911_0205_storefront_schedule_operation_key.py"),
                    ):
                        migration.upgrade()
                        migration.upgrade()

            await conn.run_sync(replay_additive_migrations)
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


async def _campaign(session, schedule=True, restore=False):
    async with session() as db:
        site = await service.create_site(db, tenant_id="schedule-owner", code="main", name="Main")
        page = await service.create_page(db, tenant_id="schedule-owner", site_id=site["id"],
                                         slug="home", title="Home")
        page_id = page["id"]
        for revision in (1, 2):
            await service.save_draft(db, tenant_id="schedule-owner", page_id=page_id,
                                     base_revision=revision - 1, schema_version=1,
                                     template="campaign", modules=[], context="merchant",
                                     actor_id="creator")
            if revision == 1:
                await service.publish_draft(db, tenant_id="schedule-owner", page_id=page_id,
                                            draft_revision=1, expected_published_revision=0,
                                            context="merchant", actor_id="creator")
        publish_at = service._utcnow() + timedelta(minutes=5)
        scheduled = None
        if schedule:
            scheduled = await service.schedule_release(
                db, tenant_id="schedule-owner", page_id=page_id, release_revision=None,
                draft_revision=2, expected_published_revision=1, publish_at=publish_at,
                actor_id="creator", **({
                    "restore_at": publish_at + timedelta(minutes=5),
                    "restore_release_revision": 1,
                } if restore else {}))
        await db.commit()
        return page_id, scheduled, publish_at


async def _schedule_request(session, page_id, publish_at, actor="worker", restore=False):
    async with session() as db:
        result = await service.schedule_release(
            db, tenant_id="schedule-owner", page_id=page_id, release_revision=None,
            draft_revision=2, expected_published_revision=1, publish_at=publish_at,
            actor_id=actor, **({
                "restore_at": publish_at + timedelta(minutes=5),
                "restore_release_revision": 1,
            } if restore else {}))
        await db.commit()
        return result


@pytest.mark.asyncio
async def test_postgres_double_worker_schedule_has_one_main_and_release(storefront_pg):
    page_id, _, publish_at = await _campaign(storefront_pg, schedule=False)
    first, second = await asyncio.gather(
        _schedule_request(storefront_pg, page_id, publish_at, "worker-a"),
        _schedule_request(storefront_pg, page_id, publish_at, "worker-b"))
    assert first == second
    async with storefront_pg() as db:
        assert await db.scalar(select(func.count()).select_from(
            ErpStorefrontPublicationSchedule).where(
                ErpStorefrontPublicationSchedule.page_id == page_id)) == 1
        assert await db.scalar(select(func.count()).select_from(
            ErpStorefrontPageRelease).where(ErpStorefrontPageRelease.page_id == page_id)) == 2


@pytest.mark.asyncio
async def test_postgres_cross_worker_retry_is_idempotent(storefront_pg):
    page_id, first, publish_at = await _campaign(storefront_pg)
    second, third = await asyncio.gather(
        _schedule_request(storefront_pg, page_id, publish_at, "retry-a"),
        _schedule_request(storefront_pg, page_id, publish_at, "retry-b"))
    assert second == first == third
    async with storefront_pg() as db:
        assert await db.scalar(select(func.count()).select_from(
            ErpStorefrontPublicationSchedule).where(
                ErpStorefrontPublicationSchedule.page_id == page_id)) == 1


@pytest.mark.asyncio
async def test_postgres_main_and_restore_retries_share_both_operation_keys(storefront_pg):
    page_id, _, publish_at = await _campaign(storefront_pg, schedule=False)
    first, second = await asyncio.gather(
        _schedule_request(storefront_pg, page_id, publish_at, "restore-a", restore=True),
        _schedule_request(storefront_pg, page_id, publish_at, "restore-b", restore=True))
    assert first == second
    assert first["restore_schedule_id"]
    async with storefront_pg() as db:
        rows = (await db.scalars(select(ErpStorefrontPublicationSchedule).where(
            ErpStorefrontPublicationSchedule.page_id == page_id))).all()
        assert len(rows) == 2
        assert len({row.operation_key for row in rows}) == 2


@pytest.mark.asyncio
async def test_postgres_duplicate_schedule_executes_one_release(storefront_pg):
    page_id, first, publish_at = await _campaign(storefront_pg)
    async with storefront_pg() as db:
        second = await service.schedule_release(
            db, tenant_id="schedule-owner", page_id=page_id,
            release_revision=first["release_revision"], expected_published_revision=1,
            publish_at=publish_at, actor_id="retry")
        await db.commit()

    async def worker():
        async with storefront_pg() as db:
            return await service.run_due_publications(db, now=publish_at + timedelta(seconds=1))

    outcomes = await asyncio.gather(worker(), worker())
    async with storefront_pg() as db:
        page = await db.get(ErpWebsitePage, page_id)
        schedules = (await db.scalars(select(ErpStorefrontPublicationSchedule).where(
            ErpStorefrontPublicationSchedule.id.in_([first["schedule_id"], second["schedule_id"]])))).all()
        releases = await db.scalar(select(func.count()).select_from(ErpStorefrontPageRelease).where(
            ErpStorefrontPageRelease.page_id == page_id))
        page_published_revision = page.storefront_published_revision
        schedule_statuses = sorted(row.status for row in schedules)
    assert sum(result["executed"] for result in outcomes) == 1
    assert sum(result["conflicted"] for result in outcomes) == 0
    assert page_published_revision == first["release_revision"] == 2
    assert second == first
    assert schedule_statuses == ["executed"]
    assert releases == 2


@pytest.mark.asyncio
async def test_postgres_schedule_retry_does_not_create_duplicate_release(storefront_pg):
    page_id, scheduled, publish_at = await _campaign(storefront_pg)
    async with storefront_pg() as db:
        retry = await service.schedule_release(
            db, tenant_id="schedule-owner", page_id=page_id,
            release_revision=None, draft_revision=2,
            expected_published_revision=1, publish_at=publish_at,
            actor_id="retry")
        await db.commit()
        releases = await db.scalar(select(func.count()).select_from(ErpStorefrontPageRelease).where(
            ErpStorefrontPageRelease.page_id == page_id))
        schedules = await db.scalar(select(func.count()).select_from(ErpStorefrontPublicationSchedule).where(
            ErpStorefrontPublicationSchedule.page_id == page_id))
    assert retry == scheduled
    assert releases == 2
    assert schedules == 1


@pytest.mark.asyncio
async def test_postgres_cancel_worker_race_preserves_committed_manual_version(storefront_pg):
    page_id, scheduled, publish_at = await _campaign(storefront_pg)
    async with storefront_pg() as db:
        manual = await service.publish_draft(
            db, tenant_id="schedule-owner", page_id=page_id, draft_revision=2,
            expected_published_revision=1, context="merchant", actor_id="manual-operator")
        await db.commit()

    async def cancel():
        async with storefront_pg() as db:
            try:
                result = await service.cancel_schedule(
                    db, tenant_id="schedule-owner", page_id=page_id,
                    schedule_id=scheduled["schedule_id"], actor_id="operator")
                await db.commit()
                return result["status"]
            except HTTPException as exc:
                assert exc.status_code == 409
                return "lost"

    async def worker():
        async with storefront_pg() as db:
            return await service.run_due_publications(db, now=publish_at + timedelta(seconds=1))

    cancelled, outcome = await asyncio.gather(cancel(), worker())
    async with storefront_pg() as db:
        page = await db.get(ErpWebsitePage, page_id)
        row = await db.get(ErpStorefrontPublicationSchedule, scheduled["schedule_id"])
        page_published_revision = page.storefront_published_revision
        schedule_status = row.status
        conflict_reason = row.conflict_reason
    assert cancelled in {"cancelled", "lost"}
    assert outcome["executed"] == 0
    assert page_published_revision == manual["published_revision"] == 3
    assert schedule_status in {"cancelled", "conflict"}
    if schedule_status == "conflict":
        assert conflict_reason == "published revision changed after scheduling"
