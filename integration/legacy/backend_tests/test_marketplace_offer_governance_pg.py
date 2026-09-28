"""Real PostgreSQL isolation checks for marketplace offer governance history."""

import importlib.util
import json
import os
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.catalog_models import MarketplaceOffer, MarketplaceOfferAudit


def _migration(name):
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
async def offer_governance_pg():
    raw_url = os.getenv("T11_OFFER_GOVERNANCE_PG_URL") or os.getenv("COMMERCE_RECEIPT_TEST_URL")
    if not raw_url:
        pytest.skip("set T11_OFFER_GOVERNANCE_PG_URL to an isolated local PostgreSQL")
    url = make_url(raw_url).set(drivername="postgresql+asyncpg")
    if url.host not in {"127.0.0.1", "localhost"} or url.port != 55439 or url.database != "postgres":
        raise ValueError("T11 governance PG tests require local PostgreSQL on 127.0.0.1:55439/postgres")

    schema = "t11_offer_governance_" + uuid.uuid4().hex
    rls_role = "t11_rls_" + uuid.uuid4().hex[:16]
    admin_engine = create_async_engine(url)
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": schema + ",public"}})
    try:
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        async with engine.begin() as conn:
            await conn.run_sync(MarketplaceOffer.__table__.create)

            def apply_migrations(sync_conn):
                with Operations.context(MigrationContext.configure(sync_conn)):
                    _migration("20260910_0194_marketplace_offer_governance.py").upgrade()
                    _migration("20260911_0201_marketplace_offer_audit_immutability.py").upgrade()

            await conn.run_sync(apply_migrations)
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"CREATE ROLE {rls_role} NOLOGIN NOSUPERUSER"))
            await conn.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {rls_role}"))
            await conn.execute(text(f"GRANT INSERT, SELECT ON {schema}.marketplace_offer_audits TO {rls_role}"))
        yield schema, engine, admin_engine, rls_role
    finally:
        await engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            await conn.execute(text(f"DROP ROLE IF EXISTS {rls_role}"))
        await admin_engine.dispose()


async def _set_identity(db, tenant_id):
    await db.execute(text("SELECT set_config('app.tenant_id', :tenant, false)"), {"tenant": tenant_id})
    await db.execute(text("SELECT set_config('app.is_service', 'false', false)"))


@pytest.mark.asyncio
async def test_offer_governance_history_is_immutable_and_paginated(offer_governance_pg):
    schema, engine, admin_engine, rls_role = offer_governance_pg
    platform_tenant = str(uuid.uuid4())
    merchant_tenant = str(uuid.uuid4())
    offer_id = str(uuid.uuid4())
    audit_ids = [f"t11-audit-{index:02d}" for index in range(26)]
    factory = async_sessionmaker(engine, expire_on_commit=False)

    async with factory() as db:
        await _set_identity(db, platform_tenant)
        db.add(MarketplaceOffer(
            id=offer_id, tenant_id=platform_tenant, catalog_product_id=str(uuid.uuid4()),
            seller_tenant_id=merchant_tenant, product_id=str(uuid.uuid4()), variant_id="variant-1",
            condition="new", identity_hash="a" * 64,
            source_snapshot={"name": "PG governance fixture", "attributes": {"size": "M"}},
            active=True, reviewed_by="platform-admin-1", reviewed_at=datetime(2026, 9, 11, 10, 0, 0),
        ))
        for index, audit_id in enumerate(audit_ids):
            db.add(MarketplaceOfferAudit(
                id=audit_id, tenant_id=platform_tenant, offer_id=offer_id,
                action="approved" if index == 0 else "reapproved", reason=f"review reason {index}",
                catalog_product_id="catalog-master-1", previous_catalog_product_id="",
                seller_tenant_id=merchant_tenant, product_id="product-1", variant_id="variant-1",
                condition="new", identity_hash="a" * 64,
                source_snapshot={"name": "PG governance fixture", "revision": index},
                reviewed_by="platform-admin-1", created_at=datetime(2026, 9, 11, 10, 0, 0),
            ))
        await db.commit()

    async with factory() as db:
        await _set_identity(db, platform_tenant)
        rows = (await db.execute(select(MarketplaceOfferAudit).order_by(
            MarketplaceOfferAudit.created_at.desc(), MarketplaceOfferAudit.id.desc()))).scalars().all()
        assert rows[0].reviewed_by == "platform-admin-1"
        assert rows[0].reason
        assert rows[0].source_snapshot["revision"] == 25

    for operation in ("update", "delete"):
        async with factory() as db:
            await _set_identity(db, platform_tenant)
            statement = (text("UPDATE marketplace_offer_audits SET reason = 'tampered' WHERE id = :id")
                         if operation == "update" else
                         text("DELETE FROM marketplace_offer_audits WHERE id = :id"))
            with pytest.raises(Exception, match="immutable"):
                await db.execute(statement, {"id": audit_ids[0]})
            await db.rollback()

    async with factory() as db:
        await db.execute(text(f"SET LOCAL ROLE {rls_role}"))
        await _set_identity(db, merchant_tenant)
        with pytest.raises(Exception, match="row-level security"):
            await db.execute(text("""
                INSERT INTO marketplace_offer_audits
                (id, tenant_id, offer_id, action, reason, catalog_product_id,
                 previous_catalog_product_id, seller_tenant_id, product_id, variant_id,
                 condition, identity_hash, source_snapshot, reviewed_by, created_at)
                VALUES ('merchant-write', :tenant, :offer, 'approved', 'forbidden',
                        'catalog-master-1', '', :seller, 'product-1', 'variant-1',
                        'new', :hash, '{}'::json, 'merchant-user', NOW())
            """), {"tenant": platform_tenant, "offer": offer_id,
                    "seller": merchant_tenant, "hash": "b" * 64})
        await db.rollback()

    async with factory() as db:
        await _set_identity(db, platform_tenant)
        async def page(page_number):
            return (await db.execute(select(MarketplaceOfferAudit.id).order_by(
                MarketplaceOfferAudit.created_at.desc(), MarketplaceOfferAudit.id.desc())
                .offset((page_number - 1) * 10).limit(10))).scalars().all()
        first_page = await page(1)
        repeated_first_page = await page(1)
        second_page = await page(2)
        assert first_page == repeated_first_page
        assert first_page + second_page == list(reversed(audit_ids))[:20]

    async with engine.begin() as conn:
        def downgrade(sync_conn):
            with Operations.context(MigrationContext.configure(sync_conn)):
                _migration("20260911_0201_marketplace_offer_audit_immutability.py").downgrade()
        await conn.run_sync(downgrade)
        trigger_count = await conn.scalar(text("""
            SELECT count(*) FROM pg_trigger
            WHERE tgname = 'trg_marketplace_offer_audit_immutable'
        """))
        assert trigger_count == 0

    report_dir = Path("/private/tmp/map-t11-offer-governance-pg")
    report_dir.mkdir(parents=True, exist_ok=True)
    (report_dir / "report.json").write_text(json.dumps({
        "schema": schema,
        "history_rows": 26,
        "operator_reason_snapshot": True,
        "immutable_update_delete_rejected": True,
        "merchant_insert_rejected_by_rls": True,
        "stable_pagination": True,
        "migration_downgrade_trigger_removed": True,
        "snapshot_409": "covered by test_review_snapshot_race_and_offer_eligibility",
    }, indent=2) + "\n")
