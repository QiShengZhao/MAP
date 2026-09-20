"""Real PostgreSQL safety checks for T11 identity-link state and audit."""

import importlib.util
import json
import os
import uuid
from datetime import datetime
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import select, text, update
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.catalog_models import MarketplaceIdentityLinkAudit, MarketplaceOffer


def _migration(name):
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / name
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
async def identity_links_pg():
    raw_url = os.getenv("T11_IDENTITY_LINK_PG_URL") or os.getenv("COMMERCE_RECEIPT_TEST_URL")
    if not raw_url:
        pytest.skip("set T11_IDENTITY_LINK_PG_URL to isolated local PostgreSQL")
    url = make_url(raw_url).set(drivername="postgresql+asyncpg")
    if url.host not in {"127.0.0.1", "localhost"} or url.port != 55439 or url.database != "postgres":
        raise ValueError("T11 identity-link PG tests require local PostgreSQL on 127.0.0.1:55439/postgres")
    schema = "t11_identity_links_" + uuid.uuid4().hex
    role = "t11_identity_rls_" + uuid.uuid4().hex[:16]
    admin_engine = create_async_engine(url)
    engine = create_async_engine(url, connect_args={"server_settings": {"search_path": schema + ",public"}})
    try:
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        async with engine.begin() as conn:
            await conn.run_sync(MarketplaceOffer.__table__.create)
            def migrate(sync_conn):
                with Operations.context(MigrationContext.configure(sync_conn)):
                    _migration("20260910_0194_marketplace_offer_governance.py").upgrade()
                    _migration("20260911_0201_marketplace_offer_audit_immutability.py").upgrade()
                    _migration("20260911_0203_marketplace_identity_link_governance.py").upgrade()
            await conn.run_sync(migrate)
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"CREATE ROLE {role} NOLOGIN NOSUPERUSER"))
            await conn.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {role}"))
            await conn.execute(text(f"GRANT INSERT, SELECT ON {schema}.marketplace_identity_link_audits TO {role}"))
        yield schema, engine, admin_engine, role
    finally:
        await engine.dispose()
        async with admin_engine.begin() as conn:
            await conn.execute(text(f"DROP SCHEMA IF EXISTS {schema} CASCADE"))
            await conn.execute(text(f"DROP ROLE IF EXISTS {role}"))
        await admin_engine.dispose()


async def _identity(db, tenant):
    await db.execute(text("SELECT set_config('app.tenant_id', :tenant, false)"), {"tenant": tenant})
    await db.execute(text("SELECT set_config('app.is_service', 'false', false)"))


@pytest.mark.asyncio
async def test_identity_link_version_audit_rls_and_immutability(identity_links_pg):
    schema, engine, admin_engine, role = identity_links_pg
    platform = str(uuid.uuid4())
    merchant = str(uuid.uuid4())
    offer_id = str(uuid.uuid4())
    factory = async_sessionmaker(engine, expire_on_commit=False)
    async with factory() as db:
        await _identity(db, platform)
        db.add(MarketplaceOffer(id=offer_id, tenant_id=platform,
            catalog_product_id="master-a", seller_tenant_id=merchant,
            product_id="product-a", variant_id="sku-a", condition="new",
            identity_hash="a" * 64, source_snapshot={"sku": "SKU-A"},
            match_basis="platform_binding", match_evidence={
                "binding_id": "t11-pg-a", "target_master_id": "master-a",
                "review_note": "reviewed"}, version=1, active=True,
            reviewed_by="operator-a", reviewed_at=datetime.utcnow()))
        await db.commit()
    async with factory() as first, factory() as second:
        await _identity(first, platform)
        await _identity(second, platform)
        first_result = await first.execute(update(MarketplaceOffer).where(
            MarketplaceOffer.id == offer_id, MarketplaceOffer.version == 1
        ).values(version=2))
        assert first_result.rowcount == 1
        await first.commit()
        second_result = await second.execute(update(MarketplaceOffer).where(
            MarketplaceOffer.id == offer_id, MarketplaceOffer.version == 1
        ).values(version=2))
        assert second_result.rowcount == 0
        await second.rollback()
    async with factory() as db:
        await _identity(db, platform)
        db.add(MarketplaceIdentityLinkAudit(
            tenant_id=platform, offer_id=offer_id, action="merged", reason="PG review",
            match_basis="platform_binding", match_evidence={"binding_id": "t11-pg-a"},
            catalog_product_id="master-a", seller_tenant_id=merchant,
            product_id="product-a", variant_id="sku-a", before_snapshot={"version": 1},
            after_snapshot={"version": 2}, expected_version=1, resulting_version=2,
            reviewed_by="operator-a"))
        await db.commit()
        with pytest.raises(Exception, match="immutable"):
            await db.execute(text("DELETE FROM marketplace_identity_link_audits"))
        await db.rollback()
    async with factory() as db:
        await db.execute(text(f"SET LOCAL ROLE {role}"))
        await _identity(db, merchant)
        with pytest.raises(Exception, match="row-level security"):
            await db.execute(text("""INSERT INTO marketplace_identity_link_audits
                (tenant_id, offer_id, action, reason, match_basis, match_evidence,
                 catalog_product_id, seller_tenant_id, product_id, variant_id,
                 before_snapshot, after_snapshot, expected_version, resulting_version, reviewed_by)
                VALUES (:tenant, :offer, 'merged', 'forbidden', 'platform_binding', '{}'::json,
                        'master-a', :seller, 'product-a', 'sku-a', '{}'::json, '{}'::json, 1, 2, 'bad')
            """), {"tenant": platform, "offer": offer_id, "seller": merchant})
        await db.rollback()
    report = Path("/private/tmp/map-t11-identity-links-pg")
    report.mkdir(parents=True, exist_ok=True)
    (report / "report.json").write_text(json.dumps({
        "version_conflict_boundary": True, "audit_immutable": True,
        "merchant_rls_insert_rejected": True, "exact_variant": "sku-a",
    }, indent=2) + "\n")
