"""T12 isolated PostgreSQL facts for Catalog bundle snapshots."""
import os
import uuid
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.backend.domain.c4_product_model import ProductBundleItem
from MAPstore.backend.domain.catalog_models import Product, ProductVariant
from MAPstore.services.shop_catalog.product_model import (
    bundle_snapshot_for_order, set_bundle_items)


pytestmark = pytest.mark.asyncio


@pytest.fixture
async def bundle_snapshot_pg():
    raw_url = os.getenv("COMMERCE_RECEIPT_TEST_URL")
    if not raw_url:
        pytest.skip("set COMMERCE_RECEIPT_TEST_URL to an isolated local PostgreSQL")
    url = make_url(raw_url).set(drivername="postgresql+asyncpg")
    if url.host not in {"127.0.0.1", "localhost"} or url.database != "postgres":
        raise ValueError("T12 PG tests require local PostgreSQL postgres")
    schema = "t12_bundle_" + uuid.uuid4().hex
    admin = create_async_engine(url)
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": schema + ",public"}})
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f"CREATE SCHEMA {schema}"))
        async with engine.begin() as conn:
            await conn.run_sync(Product.__table__.create)
            await conn.run_sync(ProductVariant.__table__.create)
            await conn.run_sync(ProductBundleItem.__table__.create)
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


async def test_postgres_bundle_snapshot_isolated_and_versioned(bundle_snapshot_pg):
    tenant = "t12-pg-merchant"
    async with bundle_snapshot_pg() as db:
        parent = Product(tenant_id=tenant, name="PG bundle", product_kind="bundle",
                         stock=0, currency="USD")
        child = Product(tenant_id=tenant, name="PG child", stock=0,
                        currency="USD")
        db.add_all([parent, child])
        await db.flush()
        variant = ProductVariant(tenant_id=tenant, product_id=child.id,
                                 sku="PG-CHILD-SKU", price_cents=2_500,
                                 stock=8, weight_g=42)
        db.add(variant)
        await db.commit()

        await set_bundle_items(
            db, tenant_id=tenant, product_id=parent.id,
            items=[{"child_id": child.id, "variant_id": variant.id, "qty": 2}])
        await db.commit()
        first = await bundle_snapshot_for_order(
            db, tenant_id=tenant, product_id=parent.id, requested_qty=2)

        await set_bundle_items(
            db, tenant_id=tenant, product_id=parent.id,
            items=[{"child_id": child.id, "variant_id": variant.id, "qty": 1}])
        await db.commit()
        second = await bundle_snapshot_for_order(
            db, tenant_id=tenant, product_id=parent.id, requested_qty=2)

    assert first["lines"][0]["sku"] == "PG-CHILD-SKU"
    assert first["lines"][0]["qty"] == 4
    assert second["lines"][0]["qty"] == 2
    assert second["bundle_version"] > first["bundle_version"]
    assert second["composition_version"] != first["composition_version"]
