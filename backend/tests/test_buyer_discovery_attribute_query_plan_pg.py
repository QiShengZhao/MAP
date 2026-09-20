"""T09 PG scale proof for tenant-safe brand + dynamic attribute discovery.

The test owns a random schema on a disposable local PostgreSQL only. It first
captures the unmodified plan, adds the smallest catalog-local covering indexes
needed by the EXISTS predicates, captures the improved plan, and drops both
indexes before dropping the schema. No fixed schema is touched.
"""

import json
import importlib.util
import os
import uuid
from datetime import datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import event, func, insert, select, text
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine

from MAPstore.backend.domain.c4_product_model import ProductAttribute, ShopAttributeDef
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.services.shop_catalog.api import (
    _attribute_filter,
    _attribute_options,
    _brand_filter,
)


REPORT = Path(os.getenv(
    "T09_PG_QUERY_PLAN_REPORT",
    "/private/tmp/map-t09-pg-query-plan/report.json",
))


def _nodes(plan):
    """Flatten PostgreSQL's JSON plan nodes for stable assertions/reporting."""
    found = []
    for item in plan:
        found.append(item)
        found.extend(_nodes(item.get("Plans", [])))
    return found


def _attribute_index_migration():
    path = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "20260911_0200_catalog_attribute_filter_indexes.py"
    spec = importlib.util.spec_from_file_location(path.stem, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


async def _explain(conn, stmt):
    compiled = stmt.compile(
        dialect=conn.dialect,
        compile_kwargs={"literal_binds": True},
    )
    sql = f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {compiled}"
    raw = await conn.scalar(text(sql))
    return raw[0]["Plan"] if isinstance(raw, list) else raw[0]["Plan"]


@pytest.mark.asyncio
async def test_pg_attribute_filter_scale_plan_and_rollback():
    raw_url = os.getenv("T09_PG_QUERY_PLAN_URL") or os.getenv("COMMERCE_RECEIPT_TEST_URL")
    if not raw_url:
        pytest.skip("set T09_PG_QUERY_PLAN_URL to local PostgreSQL 55439")
    url = make_url(raw_url).set(drivername="postgresql+asyncpg")
    if url.host not in {"127.0.0.1", "localhost"} or url.port != 55439 or url.database != "postgres":
        raise ValueError("T09 PG query-plan test requires local PostgreSQL 55439/postgres")

    suffix = uuid.uuid4().hex
    schema = "t09_attr_plan_" + suffix
    brand_def_id = str(uuid.uuid4())
    voltage_def_id = str(uuid.uuid4())
    other_brand_def_id = str(uuid.uuid4())
    other_voltage_def_id = str(uuid.uuid4())
    target_tenant = str(uuid.uuid4())
    other_tenant = str(uuid.uuid4())
    target_category = "t09-electronics"
    index_value = "ix_shop_catalog_product_attr_value"
    migration = _attribute_index_migration()
    admin = create_async_engine(url)
    engine = create_async_engine(
        url,
        connect_args={"server_settings": {"search_path": schema + ",public"}},
    )
    report = {
        "schema": schema,
        "database": "postgres",
        "host": url.host,
        "scale": {"target_products": 12000, "other_products": 3000},
            "indexes": {"value_lookup": index_value},
        "query_count": {},
        "plans": {},
        "rollback": {},
    }
    try:
        async with admin.begin() as conn:
            await conn.execute(text(f'CREATE SCHEMA "{schema}"'))
        async with engine.begin() as conn:
            for model in (Product, ShopAttributeDef, ProductAttribute):
                await conn.run_sync(model.__table__.create)
            await conn.execute(insert(ShopAttributeDef), [
                {"id": brand_def_id, "tenant_id": target_tenant, "category_id": target_category,
                 "key": "brand", "label": "Brand", "active": True},
                {"id": voltage_def_id, "tenant_id": target_tenant, "category_id": target_category,
                 "key": "voltage", "label": "Voltage", "active": True},
                {"id": other_brand_def_id, "tenant_id": other_tenant, "category_id": target_category,
                 "key": "brand", "label": "Brand", "active": True},
                {"id": other_voltage_def_id, "tenant_id": other_tenant, "category_id": target_category,
                 "key": "voltage", "label": "Voltage", "active": True},
            ])
            now = datetime.utcnow()
            products = []
            attributes = []
            for index in range(12000 + 3000):
                tenant = target_tenant if index < 12000 else other_tenant
                local = index if index < 12000 else index - 12000
                product_id = f"t09-p-{suffix[:8]}-{index:05d}"
                brand = "Northstar" if local % 20 == 0 else "Southstar"
                voltage = "110V" if local % 3 == 0 else "220V"
                products.append({
                    "id": product_id, "tenant_id": tenant,
                    "name": f"Scale Device {index}", "slug": product_id,
                    "description": "T09 PostgreSQL query plan fixture",
                    "price_cents": 2400 + local % 200, "currency": "USD",
                    "stock": 10, "category_id": target_category,
                    "active": True, "created_at": now - timedelta(seconds=index),
                })
                brand_def = brand_def_id if tenant == target_tenant else other_brand_def_id
                voltage_def = voltage_def_id if tenant == target_tenant else other_voltage_def_id
                attributes.extend([
                    {"id": f"t09-a-b-{suffix[:7]}-{index:05d}", "tenant_id": tenant,
                     "product_id": product_id, "attribute_def_id": brand_def,
                     "value_json": {"value": brand}},
                    {"id": f"t09-a-v-{suffix[:7]}-{index:05d}", "tenant_id": tenant,
                     "product_id": product_id, "attribute_def_id": voltage_def,
                     "value_json": {"value": voltage}},
                ])
            await conn.execute(insert(Product), products)
            await conn.execute(insert(ProductAttribute), attributes)
            await conn.execute(text("ANALYZE products"))
            await conn.execute(text("ANALYZE shop_attribute_defs"))
            await conn.execute(text("ANALYZE product_attributes"))

        attribute_scope = select(Product).where(
            Product.tenant_id == target_tenant,
            Product.active.is_(True),
            Product.category_id == target_category,
            _brand_filter("Northstar"),
        )
        scoped = attribute_scope.where(
            _attribute_filter("voltage", "110V"),
        )
        page_stmt = scoped.order_by(Product.created_at.desc(), Product.id.desc()).offset(40).limit(40)

        async with engine.connect() as conn:
            before = await _explain(conn, page_stmt)
            report["plans"]["before"] = before
            before_nodes = _nodes([before])
            report["plans"]["before_node_types"] = [node["Node Type"] for node in before_nodes]

            await conn.run_sync(lambda sync_conn: _run_migration(sync_conn, migration.upgrade))
            await conn.execute(text("ANALYZE shop_attribute_defs"))
            await conn.execute(text("ANALYZE product_attributes"))
            after = await _explain(conn, page_stmt)
            report["plans"]["after"] = after
            after_nodes = _nodes([after])
            report["plans"]["after_node_types"] = [node["Node Type"] for node in after_nodes]
            report["plans"]["after_index_names"] = [
                node.get("Index Name") for node in after_nodes if node.get("Index Name")
            ]

            async with AsyncSession(bind=conn, expire_on_commit=False) as db:
                total = await db.scalar(select(func.count()).select_from(scoped.subquery()))
                page = (await db.scalars(page_stmt)).all()
                assert total == 200
                assert len(page) == 40
                assert all(product.tenant_id == target_tenant for product in page)
                report["query_count"]["filtered_total"] = total
                report["query_count"]["page_size"] = len(page)

                statements = []

                def count_statement(_conn, _cursor, statement, *_args):
                    if statement.lstrip().upper().startswith(("SELECT", "WITH")):
                        statements.append(statement)

                event.listen(engine.sync_engine, "before_cursor_execute", count_statement)
                try:
                    options = await _attribute_options(db, attribute_scope)
                finally:
                    event.remove(engine.sync_engine, "before_cursor_execute", count_statement)
                voltage = next(item for item in options if item["key"] == "voltage")
                assert set(voltage["values"]) == {"110V", "220V"}
                assert len(statements) == 1
                report["query_count"]["attribute_options_selects"] = len(statements)
                report["query_count"]["attribute_option_values"] = voltage["values"]

            await conn.run_sync(lambda sync_conn: _run_migration(sync_conn, migration.downgrade))
            report["rollback"]["indexes_dropped"] = True
            report["rollback"]["value_index"] = await conn.scalar(
                text("SELECT to_regclass(:name)"), {"name": f"{schema}.{index_value}"}
            )
            assert report["rollback"]["value_index"] is None
    finally:
        async with admin.begin() as conn:
            await conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        await engine.dispose()
        await admin.dispose()
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(json.dumps(report, indent=2, default=str), encoding="utf-8")

    assert report["query_count"]["attribute_options_selects"] == 1
    assert report["rollback"]["indexes_dropped"] is True
    assert index_value in report["plans"]["after_index_names"]


def _run_migration(sync_conn, operation):
    with Operations.context(MigrationContext.configure(sync_conn)):
        operation()
