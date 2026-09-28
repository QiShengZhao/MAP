"""T09 final PostgreSQL scale evidence for Catalog and saved searches.

This test owns a random schema on the disposable local PostgreSQL instance.
The generated rows are explicitly performance fixtures, not merchant data.
The catalog fixture has 15,000 products and 30,000 dynamic-attribute rows,
then exercises every buyer hard condition before deterministic pagination.
The saved-search part verifies PostgreSQL tenant RLS plus the application
account scope used by the Catalog API.  No API success is stubbed and no
production provider is called.
"""

import importlib.util
import json
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import case, func, insert, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from MAPstore.backend.domain.c4_product_model import ProductAttribute, ShopAttributeDef
from MAPstore.backend.domain.catalog_models import (
    Product, ProductReview, ProductVariant, ShopSavedSearch,
)
from MAPstore.services.shop_catalog.api import _attribute_filter, _brand_filter


REPORT_ROOT = Path(os.getenv("T09_PG_FINAL_REPORT", "/private/tmp/map-t09-pg-final"))


def _nodes(node):
    if not node:
        return []
    out = [node]
    for child in node.get("Plans", []):
        out.extend(_nodes(child))
    return out


def _migration(filename):
    path = Path(__file__).parents[1] / "alembic" / "versions" / filename
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _explain(conn, statement):
    compiled = statement.compile(
        dialect=conn.dialect,
        compile_kwargs={"literal_binds": True},
    )
    raw = await conn.scalar(text(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {compiled}"))
    return raw[0]["Plan"] if isinstance(raw, list) else raw[0]["Plan"]


def _run_migration(sync_conn, operation):
    with Operations.context(MigrationContext.configure(sync_conn)):
        operation()


def _local_pg_url(env_name):
    raw = os.getenv(env_name) or os.getenv("COMMERCE_RECEIPT_TEST_URL")
    if not raw:
        pytest.skip(f"set {env_name} to isolated local PostgreSQL 55439")
    url = make_url(raw)
    if url.host not in {"127.0.0.1", "localhost"} or url.port != 55439 or url.database != "postgres":
        raise ValueError("T09 final PG test requires local PostgreSQL 55439/postgres")
    return url.set(drivername="postgresql+asyncpg")


@pytest.mark.asyncio
async def test_t09_catalog_pg_scale_filters_plan_and_stable_pagination():
    url = _local_pg_url("T09_PG_FINAL_URL")
    suffix = uuid.uuid4().hex
    schema = f"t09_final_catalog_{suffix}"
    target_tenant = f"t09-target-{suffix[:8]}"
    other_tenant = f"t09-other-{suffix[:8]}"
    target_category = f"t09-category-{suffix[:8]}"
    us_zone = f"t09-us-{suffix[:8]}"
    brand_def = str(uuid.uuid4())
    voltage_def = str(uuid.uuid4())
    other_brand_def = str(uuid.uuid4())
    other_voltage_def = str(uuid.uuid4())
    attr_index = "ix_shop_catalog_product_attr_value"
    report = {
        "fixture": {
            "kind": "synthetic_performance_fixture",
            "target_products": 12000,
            "other_tenant_products": 3000,
            "product_attribute_rows": 30000,
            "not_merchant_business_data": True,
        },
        "schema": schema,
        "filters": {
            "tenant": target_tenant,
            "category": target_category,
            "brand": "Northstar",
            "attribute": {"key": "voltage", "value": "110V"},
            "in_stock": True,
            "min_rating": 4,
            "price_cents": [2300, 2500],
            "destination_zone": us_zone,
        },
        "pagination": {},
        "plans": {},
        "indexes": {},
    }
    admin = create_async_engine(url)
    # Do not fall back to public: the saved-search migration must be evaluated
    # against this fixture's random schema, not a same-named public table.
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": schema}}
    )
    records = {}
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        async with engine.begin() as conn:
            for model in (Product, ProductVariant, ProductReview, ProductAttribute, ShopAttributeDef):
                await conn.run_sync(model.__table__.create)
            await conn.execute(insert(ShopAttributeDef), [
                {"id": brand_def, "tenant_id": target_tenant, "category_id": target_category,
                 "key": "brand", "label": "Brand", "active": True},
                {"id": voltage_def, "tenant_id": target_tenant, "category_id": target_category,
                 "key": "voltage", "label": "Voltage", "active": True},
                {"id": other_brand_def, "tenant_id": other_tenant, "category_id": target_category,
                 "key": "brand", "label": "Brand", "active": True},
                {"id": other_voltage_def, "tenant_id": other_tenant, "category_id": target_category,
                 "key": "voltage", "label": "Voltage", "active": True},
            ])
            now = datetime.utcnow()
            products, variants, attrs, reviews = [], [], [], []
            expected = []
            for index in range(15000):
                tenant = target_tenant if index < 12000 else other_tenant
                local = index if index < 12000 else index - 12000
                product_id = f"t09-final-p-{suffix[:8]}-{index:05d}"
                brand = "Northstar" if local % 5 == 0 else "Southstar"
                voltage = "110V" if local % 2 == 0 else "220V"
                base_price = 2200 + local % 500
                stock = 10 if local % 7 else 0
                zone = us_zone if local % 2 == 0 else f"t09-ca-{suffix[:8]}"
                variant_id = ""
                effective_price = base_price
                effective_in_stock = stock > 0
                if local % 10 == 0:
                    variant_id = f"t09-final-v-{suffix[:8]}-{index:05d}"
                    variant_stock = 5 if local % 20 == 0 else 0
                    effective_price = 2400 + local % 160
                    effective_in_stock = variant_stock > 0
                    variants.append({
                        "id": variant_id, "tenant_id": tenant, "product_id": product_id,
                        "sku": f"T09-FINAL-{index:05d}", "options": {"Finish": "A"},
                        "price_cents": effective_price, "stock": variant_stock,
                        "reserved_stock": 0, "safety_stock": 0, "active": True,
                        "created_at": now - timedelta(seconds=index),
                    })
                products.append({
                    "id": product_id, "tenant_id": tenant, "name": f"T09 Scale Device {index}",
                    "slug": product_id, "description": "synthetic T09 PostgreSQL fixture",
                    "price_cents": base_price, "currency": "USD", "stock": stock,
                    "reserved_stock": 0, "safety_stock": 0, "category_id": target_category,
                    "zone_id": zone, "active": True,
                    "created_at": now - timedelta(seconds=index),
                })
                defs = (brand_def, voltage_def) if tenant == target_tenant else (other_brand_def, other_voltage_def)
                attrs.extend([
                    {"id": f"t09-final-ab-{suffix[:7]}-{index:05d}", "tenant_id": tenant,
                     "product_id": product_id, "attribute_def_id": defs[0], "value_json": {"value": brand}},
                    {"id": f"t09-final-av-{suffix[:7]}-{index:05d}", "tenant_id": tenant,
                     "product_id": product_id, "attribute_def_id": defs[1], "value_json": {"value": voltage}},
                ])
                if tenant == target_tenant and local % 6 == 0:
                    reviews.append({
                        "id": f"t09-final-r-{suffix[:8]}-{index:05d}",
                        "tenant_id": tenant, "product_id": product_id, "user_id": f"buyer-{index}",
                        "order_id": f"order-{index}", "order_item_id": f"item-{suffix[:8]}-{index}",
                        "rating": 5, "status": "published", "created_at": now,
                    })
                if (tenant == target_tenant and brand == "Northstar" and voltage == "110V"
                        and effective_in_stock and 2300 <= effective_price <= 2500
                        and local % 6 == 0 and zone == us_zone):
                    expected.append((product_id, effective_price))
                records[product_id] = {
                    "tenant": tenant, "brand": brand, "voltage": voltage, "stock": effective_in_stock,
                    "price": effective_price, "rating": 5 if local % 6 == 0 and tenant == target_tenant else 0,
                    "zone": zone,
                }
            await conn.execute(insert(Product), products)
            await conn.execute(insert(ProductVariant), variants)
            await conn.execute(insert(ProductAttribute), attrs)
            await conn.execute(insert(ProductReview), reviews)
            await conn.execute(text("ANALYZE products"))
            await conn.execute(text("ANALYZE product_variants"))
            await conn.execute(text("ANALYZE product_attributes"))
            await conn.execute(text("ANALYZE product_reviews"))

        # The API uses id DESC as the deterministic tie-breaker for price sorting.
        expected_ids = []
        for price in sorted({item[1] for item in expected}):
            expected_ids.extend(sorted((pid for pid, p in expected if p == price), reverse=True))

        variant_min = select(func.min(case(
            (ProductVariant.price_cents > 0, ProductVariant.price_cents),
            else_=Product.price_cents,
        ))).where(
            ProductVariant.product_id == Product.id,
            ProductVariant.tenant_id == Product.tenant_id,
            ProductVariant.active.is_(True),
        ).correlate(Product).scalar_subquery()
        price = func.coalesce(variant_min, Product.price_cents)
        ratings = select(
            ProductReview.product_id, ProductReview.tenant_id,
            func.avg(ProductReview.rating).label("average"),
            func.count().label("count"),
        ).where(
            ProductReview.status == "published",
            ProductReview.tenant_id == target_tenant,
        ).group_by(ProductReview.product_id, ProductReview.tenant_id).subquery()
        any_variants = select(ProductVariant.id).where(
            ProductVariant.product_id == Product.id,
            ProductVariant.tenant_id == Product.tenant_id,
        )
        active_variants = any_variants.where(ProductVariant.active.is_(True))
        stmt = select(Product.id).where(
            Product.active.is_(True), Product.tenant_id == target_tenant,
            Product.category_id == target_category, Product.zone_id == us_zone,
            price >= 2300, price <= 2500,
            _brand_filter("Northstar"), _attribute_filter("voltage", "110V"),
            ratings.c.average >= 4,
            Product.sale_policy["kind"].as_string().in_(["digital", "subscription"])
            | ((Product.sale_policy["kind"].as_string() == "preorder")
               & (Product.sale_policy["preorder_capacity"].as_integer() > Product.preorder_reserved))
            | active_variants.where(ProductVariant.stock > 0).exists()
            | (~any_variants.exists() & (Product.stock > 0)),
        ).outerjoin(
            ratings, (ratings.c.product_id == Product.id) & (ratings.c.tenant_id == Product.tenant_id)
        )
        page_one_stmt = stmt.order_by(price.asc(), Product.id.desc()).offset(0).limit(40)
        page_two_stmt = stmt.order_by(price.asc(), Product.id.desc()).offset(40).limit(40)

        async with engine.connect() as conn:
            migration = _migration("20260911_0200_catalog_attribute_filter_indexes.py")
            before = await _explain(conn, page_one_stmt)
            report["plans"]["before_attribute_index"] = {
                "node_types": [node.get("Node Type") for node in _nodes(before)],
                "execution_ms": before.get("Actual Total Time"),
                "index_names": [node.get("Index Name") for node in _nodes(before) if node.get("Index Name")],
            }
            await conn.run_sync(lambda sync_conn: _run_migration(sync_conn, migration.upgrade))
            await conn.execute(text("ANALYZE product_attributes"))
            after = await _explain(conn, page_one_stmt)
            report["plans"]["after_attribute_index"] = {
                "node_types": [node.get("Node Type") for node in _nodes(after)],
                "execution_ms": after.get("Actual Total Time"),
                "index_names": [node.get("Index Name") for node in _nodes(after) if node.get("Index Name")],
            }
            count = await conn.scalar(select(func.count()).select_from(stmt.subquery()))
            first = (await conn.scalars(page_one_stmt)).all()
            second = (await conn.scalars(page_two_stmt)).all()
            actual_ids = first + second
            assert count == len(expected_ids)
            assert actual_ids == expected_ids[:80]
            assert len(set(actual_ids)) == len(actual_ids)
            assert {records[row_id]["tenant"] for row_id in actual_ids} == {target_tenant}
            assert all(
                records[row_id]["brand"] == "Northstar"
                and records[row_id]["voltage"] == "110V"
                and records[row_id]["stock"]
                and records[row_id]["rating"] >= 4
                and 2300 <= records[row_id]["price"] <= 2500
                and records[row_id]["zone"] == us_zone
                for row_id in actual_ids
            )
            report["pagination"] = {
                "filtered_total": count,
                "page_size": 40,
                "page_one": len(first),
                "page_two": len(second),
                "stable_first_80": True,
                "duplicate_ids": 0,
                "expected_filter_order": "all hard conditions -> sort(price ASC, id DESC) -> OFFSET/LIMIT",
            }
            report["indexes"]["attribute_value_index"] = await conn.scalar(
                text("SELECT to_regclass(:name)"), {"name": f"{schema}.{attr_index}"}
            )
            await conn.run_sync(lambda sync_conn: _run_migration(sync_conn, migration.downgrade))
            assert await conn.scalar(
                text("SELECT to_regclass(:name)"), {"name": f"{schema}.{attr_index}"}
            ) is None
            report["indexes"]["upgrade_downgrade"] = "passed"
    finally:
        REPORT_ROOT.mkdir(parents=True, exist_ok=True)
        (REPORT_ROOT / "catalog-scale.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        async with admin.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await engine.dispose()
        await admin.dispose()


@pytest.mark.asyncio
async def test_t09_saved_search_pg_rls_and_account_scope():
    url = _local_pg_url("T09_PG_FINAL_URL")
    suffix = uuid.uuid4().hex
    schema = f"t09_final_saved_{suffix}"
    role = f"t09_final_rls_{suffix[:16]}"
    report = {
        "fixture": {"kind": "synthetic_security_fixture", "not_merchant_business_data": True},
        "schema": schema,
        "rls": {},
        "account_scope": {},
        "plans": {},
    }
    admin = create_async_engine(url)
    engine = create_async_engine(
        url, connect_args={"server_settings": {"search_path": schema}}
    )
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        migration = _migration("20260911_0204s_shop_saved_searches.py")
        async with engine.begin() as conn:
            def migrate(sync_conn):
                migration_context = MigrationContext.configure(
                    sync_conn,
                    opts={
                        "version_table": "alembic_version",
                        "version_table_schema": schema,
                    },
                )
                migration_context._ensure_version_table()
                with Operations.context(migration_context):
                    migration.upgrade()
            await conn.run_sync(migrate)
            assert await conn.scalar(
                text(
                    "SELECT EXISTS ("
                    "SELECT 1 FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = :schema AND c.relname = :table_name"
                    ")"
                ),
                {"schema": schema, "table_name": "shop_saved_searches"},
            )
            assert await conn.scalar(
                text(
                    "SELECT EXISTS ("
                    "SELECT 1 FROM pg_class c "
                    "JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = :schema AND c.relname = 'alembic_version'"
                    ")"
                ),
                {"schema": schema},
            )
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE ROLE "{role}" NOLOGIN NOSUPERUSER'))
            await conn.execute(text(f'GRANT USAGE ON SCHEMA "{schema}" TO "{role}"'))
            await conn.execute(text(f'GRANT SELECT, INSERT, UPDATE, DELETE ON "{schema}".shop_saved_searches TO "{role}"'))
            await conn.execute(text(f'ALTER DEFAULT PRIVILEGES IN SCHEMA "{schema}" GRANT SELECT ON TABLES TO "{role}"'))
            await conn.execute(text(
                f"INSERT INTO \"{schema}\".shop_saved_searches "
                "(id, tenant_id, user_id, query, search, search_key, created_at, updated_at) "
                "VALUES ('saved-b', 'tenant-b', 'buyer-b', 'B', 'q=b', 'q=b', now(), now())"
            ))
        async with engine.begin() as conn:
            await conn.execute(text(f'SET ROLE "{role}"'))
            await conn.execute(text("SELECT set_config('app.tenant_id', 'tenant-a', false)"))
            await conn.execute(text("SELECT set_config('app.is_service', 'false', false)"))
            await conn.execute(ShopSavedSearch.__table__.insert().values(
                id="saved-a", tenant_id="tenant-a", user_id="buyer-a", query="A",
                search="q=a", search_key="q=a",
            ))
            await conn.execute(ShopSavedSearch.__table__.insert().values(
                id="saved-a2", tenant_id="tenant-a", user_id="buyer-b", query="A2",
                search="q=a2", search_key="q=a2",
            ))
            visible_tenant = (await conn.execute(select(
                ShopSavedSearch.tenant_id, ShopSavedSearch.user_id,
            ))).all()
            scoped = (await conn.execute(select(
                ShopSavedSearch.tenant_id, ShopSavedSearch.user_id,
            ).where(
                ShopSavedSearch.tenant_id == "tenant-a",
                ShopSavedSearch.user_id == "buyer-a",
            ))).all()
            explain = await conn.scalar(text(
                f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) SELECT id FROM \"{schema}\".shop_saved_searches "
                "WHERE tenant_id = 'tenant-a' AND user_id = 'buyer-a' "
                "ORDER BY updated_at DESC, id DESC LIMIT 50"
            ))
        assert {row.tenant_id for row in visible_tenant} == {"tenant-a"}
        assert len(visible_tenant) == 2
        assert len(scoped) == 1 and scoped[0].user_id == "buyer-a"
        report["rls"] = {"tenant_a_visible": len(visible_tenant), "foreign_tenant_visible": 0}
        report["account_scope"] = {"tenant_a_buyer_a_visible": len(scoped), "tenant_a_buyer_b_hidden": True}
        plan = explain[0]["Plan"] if isinstance(explain, list) else explain[0]["Plan"]
        report["plans"]["saved_search_scope"] = {
            "node_types": [node.get("Node Type") for node in _nodes(plan)],
            "index_names": [node.get("Index Name") for node in _nodes(plan) if node.get("Index Name")],
            "execution_ms": plan.get("Actual Total Time"),
        }
    finally:
        REPORT_ROOT.mkdir(parents=True, exist_ok=True)
        (REPORT_ROOT / "saved-search-rls.json").write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")
        await engine.dispose()
        async with admin.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
            await conn.execute(text(f'DROP ROLE IF EXISTS "{role}"'))
        await admin.dispose()
