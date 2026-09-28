"""Real SQLite transactions and real ASGI mesh for schedule management."""
from datetime import timedelta
import importlib.util
import asyncio
from pathlib import Path

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, func, inspect, select
from alembic.migration import MigrationContext
from alembic.operations import Operations

from MAPstore.services.shop_erp import storefront_publishing as service
from MAPstore.backend.domain.c5_storefront_models import ErpStorefrontPublicationSchedule as Job
from MAPstore.backend.domain.erp_models import ErpWebsitePage


async def campaign(db, tenant="schedule-owner", delay=600):
    site = await service.create_site(db, tenant_id=tenant, code="main", name="Main")
    page = await service.create_page(db, tenant_id=tenant, site_id=site["id"], slug="home", title="Home")
    page_id = page["id"]
    for revision in (1, 2):
        await service.save_draft(db, tenant_id=tenant, page_id=page_id, base_revision=revision - 1,
                                 schema_version=1, template="campaign", modules=[], context="merchant", actor_id="creator")
        if revision == 1:
            await service.publish_draft(db, tenant_id=tenant, page_id=page_id, draft_revision=1,
                                        expected_published_revision=0, context="merchant", actor_id="creator")
    start = service._utcnow() + timedelta(seconds=delay)
    scheduled = await service.schedule_release(db, tenant_id=tenant, page_id=page_id,
        release_revision=None, draft_revision=2, expected_published_revision=1,
        publish_at=start, restore_at=start + timedelta(seconds=delay),
        restore_release_revision=1, actor_id="creator")
    await db.commit()
    return page_id, scheduled, start


@pytest.mark.asyncio
async def test_cancel_linked_jobs_is_atomic_audited_and_tenant_scoped(db_session):
    page_id, job, start = await campaign(db_session)
    with pytest.raises(HTTPException) as denied:
        await service.cancel_schedule(db_session, tenant_id="another", page_id=page_id,
                                       schedule_id=job["schedule_id"], actor_id="intruder")
    assert denied.value.status_code == 404
    await db_session.rollback()
    result = await service.cancel_schedule(db_session, tenant_id="schedule-owner", page_id=page_id,
                                           schedule_id=job["schedule_id"], actor_id="canceller")
    assert set(result["cancelled_schedule_ids"]) == {job["schedule_id"], job["restore_schedule_id"]}
    await db_session.rollback()
    listing = await service.list_schedules(db_session, tenant_id="schedule-owner", page_id=page_id)
    assert {row["status"] for row in listing["schedules"]} == {"scheduled"}
    await service.cancel_schedule(db_session, tenant_id="schedule-owner", page_id=page_id,
                                   schedule_id=job["schedule_id"], actor_id="canceller")
    await db_session.commit()
    listing = await service.list_schedules(db_session, tenant_id="schedule-owner", page_id=page_id,
                                           status="cancelled", limit=1)
    assert listing["total"] == 2 and len(listing["schedules"]) == 1
    assert listing["schedules"][0]["cancelled_by"] == "canceller"
    assert listing["schedules"][0]["cancelled_at"].endswith("Z")
    assert listing["schedules"][0]["executed_at"] is None
    assert await service.run_due_publications(db_session, now=start + timedelta(hours=1)) == {
        "scanned": 0, "executed": 0, "conflicted": 0}
    assert await db_session.scalar(select(ErpWebsitePage.storefront_published_revision).where(
        ErpWebsitePage.id == page_id)) == 1
    with pytest.raises(HTTPException) as repeated:
        await service.cancel_schedule(db_session, tenant_id="schedule-owner", page_id=page_id,
                                       schedule_id=job["schedule_id"], actor_id="second")
    assert repeated.value.status_code == 409


@pytest.mark.asyncio
async def test_schedule_retry_is_idempotent_without_duplicate_release_or_restore(db_session):
    page_id, scheduled, start = await campaign(db_session)
    retry = await service.schedule_release(
        db_session, tenant_id="schedule-owner", page_id=page_id,
        release_revision=None, draft_revision=2,
        expected_published_revision=1, publish_at=start,
        restore_at=start + timedelta(seconds=600), restore_release_revision=1,
        actor_id="retry", context="merchant")
    assert retry == scheduled
    from MAPstore.backend.domain.c5_storefront_models import ErpStorefrontPageRelease
    assert await db_session.scalar(select(func.count()).select_from(Job).where(
        Job.page_id == page_id)) == 2
    assert await db_session.scalar(select(func.count()).select_from(ErpStorefrontPageRelease).where(
        ErpStorefrontPageRelease.page_id == page_id)) == 2


@pytest.mark.asyncio
async def test_schedule_operation_key_keeps_semantically_different_requests_separate(db_session):
    page_id, scheduled, start = await campaign(db_session)
    different = await service.schedule_release(
        db_session, tenant_id="schedule-owner", page_id=page_id,
        release_revision=scheduled["release_revision"], expected_published_revision=1,
        publish_at=start + timedelta(seconds=1), actor_id="different")
    assert different["schedule_id"] != scheduled["schedule_id"]
    assert different["publish_at"] != scheduled["publish_at"]
    assert await db_session.scalar(select(func.count()).select_from(Job).where(
        Job.page_id == page_id)) == 3


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["restore", "cancel_restore", "manual"])
async def test_real_tick_publish_restore_and_manual_protection(db_session, finish):
    page_id, job, start = await campaign(db_session)
    result = await service.run_due_publications(db_session, now=start + timedelta(seconds=1))
    assert result == {"scanned": 1, "executed": 1, "conflicted": 0}
    assert await db_session.scalar(select(ErpWebsitePage.storefront_published_revision).where(
        ErpWebsitePage.id == page_id)) == 2
    with pytest.raises(HTTPException) as terminal:
        await service.cancel_schedule(db_session, tenant_id="schedule-owner", page_id=page_id,
                                       schedule_id=job["schedule_id"], actor_id="operator")
    assert terminal.value.status_code == 409
    await db_session.rollback()
    if finish == "cancel_restore":
        await service.cancel_schedule(db_session, tenant_id="schedule-owner", page_id=page_id,
                                       schedule_id=job["restore_schedule_id"], actor_id="operator")
        await db_session.commit()
    elif finish == "manual":
        await service.publish_draft(db_session, tenant_id="schedule-owner", page_id=page_id,
                                    draft_revision=2, expected_published_revision=2,
                                    context="merchant", actor_id="manual-operator")
        await db_session.commit()
    result = await service.run_due_publications(db_session, now=start + timedelta(minutes=11))
    expected = {"restore": (1, 1, 0), "cancel_restore": (2, 0, 0), "manual": (3, 0, 1)}[finish]
    assert result["executed"] == expected[1] and result["conflicted"] == expected[2]
    assert await db_session.scalar(select(ErpWebsitePage.storefront_published_revision).where(
        ErpWebsitePage.id == page_id)) == expected[0]


@pytest.mark.asyncio
async def test_real_http_authorization_pagination_and_cancel(client, db_session):
    credentials = {"email": "schedule-owner@example.com", "password": "Str0ng!Passw0rd"}
    registered = await client.post("/v1/auth/register", json={**credentials, "tenant_name": "Schedule owner"})
    assert registered.status_code == 201, registered.text
    tenant = registered.json()["tenant_id"]
    logged = await client.post("/v1/auth/login", json=credentials)
    headers = {"Authorization": "Bearer " + logged.json()["access_token"]}
    page_id, job, _ = await campaign(db_session, tenant)
    path = f"/v1/erp/storefront/pages/{page_id}/schedules"
    assert (await client.get(path)).status_code == 401
    response = await client.get(path, headers=headers, params={"limit": 1, "offset": 1})
    assert response.status_code == 200, response.text
    assert response.json()["total"] == 2
    assert len(response.json()["schedules"]) == 1
    assert (await client.get(path, headers=headers, params={"status": "bad"})).status_code == 422
    foreign_page, foreign_job, _ = await campaign(db_session, "foreign-tenant")
    assert (await client.get(f"/v1/erp/storefront/pages/{foreign_page}/schedules", headers=headers)).status_code == 404
    assert (await client.post(path + f"/{foreign_job['schedule_id']}/cancel", headers=headers)).status_code == 404
    assert (await client.get(path.replace("/v1/erp/", "/v1/platform/"), headers=headers)).status_code == 403
    response = await client.post(path + f"/{job['schedule_id']}/cancel", headers=headers)
    assert response.status_code == 200, response.text
    assert len(response.json()["cancelled_schedule_ids"]) == 2
    assert response.json()["cancelled_by"] == registered.json()["user_id"]
    assert (await client.post(path + f"/{job['schedule_id']}/cancel", headers=headers)).status_code == 409


def test_0196_upgrade_idempotence_and_downgrade_preserves_audit(tmp_path):
    source = Path(__file__).resolve().parents[3] / "integration/legacy/thor_alembic_versions/20260910_0196_storefront_schedule_cancellation.py"
    spec = importlib.util.spec_from_file_location("storefront_0196", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = create_engine(f"sqlite:///{tmp_path}/migration.db")
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE erp_storefront_publication_schedules (id VARCHAR(36) PRIMARY KEY, status VARCHAR(24))")
        conn.exec_driver_sql("INSERT INTO erp_storefront_publication_schedules VALUES ('legacy', 'scheduled')")
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
            module.upgrade()
            with pytest.raises(RuntimeError, match="Preserve"):
                module.downgrade()
        assert conn.exec_driver_sql("SELECT parent_schedule_id, cancelled_at, cancelled_by FROM erp_storefront_publication_schedules").one() == (None, None, None)
        assert {"parent_schedule_id", "cancelled_by", "cancelled_at"}.issubset(
            {column["name"] for column in inspect(conn).get_columns("erp_storefront_publication_schedules")})
    engine.dispose()


def test_0205_upgrade_backfills_legacy_operation_keys_and_replays(tmp_path):
    source = Path(__file__).resolve().parents[3] / "integration/legacy/thor_alembic_versions/20260911_0205_storefront_schedule_operation_key.py"
    spec = importlib.util.spec_from_file_location("storefront_0205", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    engine = create_engine(f"sqlite:///{tmp_path}/operation-key.db")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE erp_storefront_publication_schedules "
            "(id VARCHAR(36) PRIMARY KEY, status VARCHAR(24))")
        conn.exec_driver_sql(
            "INSERT INTO erp_storefront_publication_schedules VALUES "
            "('legacy-row', 'scheduled')")
        with Operations.context(MigrationContext.configure(conn)):
            module.upgrade()
            module.upgrade()
        assert conn.exec_driver_sql(
            "SELECT operation_key FROM erp_storefront_publication_schedules").one() == (
                "legacy:legacy-row",)
        operation_column = next(column for column in inspect(conn).get_columns(
            "erp_storefront_publication_schedules") if column["name"] == "operation_key")
        assert operation_column["nullable"] is False
        with pytest.raises(Exception):
            conn.exec_driver_sql(
                "INSERT INTO erp_storefront_publication_schedules "
                "(id, status, operation_key) VALUES "
                "('duplicate', 'scheduled', 'legacy:legacy-row')")
    engine.dispose()


@pytest.mark.asyncio
async def test_cancel_and_tick_compete_using_independent_db_sessions(db_session, db_engines):
    from sqlalchemy.ext.asyncio import async_sessionmaker
    from thor.core.db_bindings import ERP

    page_id, job, start = await campaign(db_session)
    factory = async_sessionmaker(db_engines[ERP], expire_on_commit=False)

    async def cancel():
        async with factory() as db:
            try:
                result = await service.cancel_schedule(db, tenant_id="schedule-owner", page_id=page_id,
                                                       schedule_id=job["schedule_id"], actor_id="racer")
                await db.commit()
                return result["status"]
            except HTTPException as exc:
                assert exc.status_code == 409
                await db.rollback()
                return "lost"

    async def tick():
        async with factory() as db:
            return await service.run_due_publications(db, now=start + timedelta(seconds=1))

    cancelled, tick_result = await asyncio.gather(cancel(), tick())
    async with factory() as db:
        row = await db.get(Job, job["schedule_id"])
        page = await db.get(ErpWebsitePage, page_id)
        assert (row.status, page.storefront_published_revision) in {("cancelled", 1), ("executed", 2)}
        if cancelled == "cancelled":
            assert tick_result["executed"] == 0
        else:
            assert tick_result["executed"] == 1


@pytest.mark.asyncio
async def test_legacy_tasks_are_not_inferred_and_restore_links_fail_closed(db_session):
    page_id, job, start = await campaign(db_session)
    root = await db_session.get(Job, job["schedule_id"])
    unrelated = Job(tenant_id="schedule-owner", page_id=page_id, release_revision=1,
                    expected_published_revision=root.release_revision, publish_at=start,
                    status="scheduled", created_by="legacy")
    db_session.add(unrelated)
    await db_session.commit()
    unrelated_id = unrelated.id
    await service.cancel_schedule(db_session, tenant_id="schedule-owner", page_id=page_id,
                                   schedule_id=job["schedule_id"], actor_id="operator")
    await db_session.commit()
    listing = await service.list_schedules(db_session, tenant_id="schedule-owner", page_id=page_id)
    legacy = next(row for row in listing["schedules"] if row["schedule_id"] == unrelated_id)
    assert legacy["status"] == "scheduled" and legacy["relationship"] == "unlinked"
    assert legacy["relationship_note"]
    # A bad same-page link to a foreign or absent parent cannot publish.
    unrelated.parent_schedule_id = "missing-or-foreign-parent"
    unrelated.expected_published_revision = 1
    await db_session.commit()
    outcome = await service.run_due_publications(db_session, now=start + timedelta(seconds=1))
    assert outcome["executed"] == 0 and outcome["conflicted"] == 1
    await db_session.refresh(unrelated)
    assert unrelated.conflict_reason == "linked publication did not execute"


@pytest.mark.asyncio
@pytest.mark.parametrize("manual", [False, True])
async def test_wall_clock_tick_without_overriding_worker_time(db_session, manual):
    page_id, _, start = await campaign(db_session, delay=1)
    await asyncio.sleep(max(0, (start - service._utcnow()).total_seconds()) + 0.05)
    assert (await service.run_due_publications(db_session))["executed"] == 1
    if manual:
        await service.publish_draft(db_session, tenant_id="schedule-owner", page_id=page_id,
                                    draft_revision=2, expected_published_revision=2,
                                    context="merchant", actor_id="manual-after-tick")
        await db_session.commit()
    await asyncio.sleep(max(0, (start + timedelta(seconds=1) - service._utcnow()).total_seconds()) + 0.05)
    result = await service.run_due_publications(db_session)
    assert result["executed"] == (0 if manual else 1)
    assert result["conflicted"] == (1 if manual else 0)
    assert await db_session.scalar(select(ErpWebsitePage.storefront_published_revision).where(
        ErpWebsitePage.id == page_id)) == (3 if manual else 1)


@pytest.mark.asyncio
async def test_owner_release_upgrades_legacy_schedule_columns(tmp_path):
    from sqlalchemy.ext.asyncio import create_async_engine
    from thor.core.db_bindings import ERP
    from MAPstore.scripts import commerce_schema_release as release

    source = Path(__file__).resolve().parents[3] / "integration/legacy/thor_alembic_versions/20260910_0193_storefront_publication.py"
    spec = importlib.util.spec_from_file_location("storefront_0193", source)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    url = f"sqlite+aiosqlite:///{tmp_path}/owner-release.db"
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            def old_schema(sync):
                with Operations.context(MigrationContext.configure(sync)):
                    module.upgrade()
                sync.exec_driver_sql("INSERT INTO erp_storefront_publication_schedules "
                    "(id,tenant_id,page_id,release_revision,publish_at,created_at) "
                    "VALUES ('old','owner','page',1,'2030-01-01','2026-09-10')")
            await conn.run_sync(old_schema)
            target = release.ReleaseTarget(ERP, url)
            await release._bootstrap_owner(conn, target)
            assert await release._schema_contract_issues(conn, target) == []
            row = (await conn.exec_driver_sql("SELECT parent_schedule_id,cancelled_by,cancelled_at "
                                              "FROM erp_storefront_publication_schedules WHERE id='old'")).one()
            assert row == (None, None, None)
    finally:
        await engine.dispose()
