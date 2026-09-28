"""PostgreSQL RLS proof for the platform-owned category mapping migration."""

import importlib.util
import os
import uuid
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text


def _migration():
    path = Path(__file__).resolve().parents[3] / "integration/legacy/thor_alembic_versions/20260911_0199_platform_category_mappings.py"
    spec = importlib.util.spec_from_file_location("platform_category_mappings_pg", path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def test_platform_category_mapping_postgres_force_rls_and_tenant_isolation():
    url = os.environ.get("CATALOG_SEARCH_TEST_URL")
    if not url:
        pytest.skip("requires isolated PostgreSQL")
    engine = create_engine(url)
    suffix = uuid.uuid4().hex
    schema, role = f"category_map_{suffix}", f"category_reader_{suffix}"
    table = "platform_category_mappings"
    try:
        with engine.connect() as conn:
            tx = conn.begin()
            try:
                conn.execute(text(f"CREATE SCHEMA {schema}"))
                conn.execute(text(f"SET LOCAL search_path TO {schema}, public"))
                with Operations.context(MigrationContext.configure(conn)):
                    _migration().upgrade()
                rls = conn.execute(text("""
                    SELECT c.relrowsecurity, c.relforcerowsecurity
                    FROM pg_class c
                    JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname = :schema AND c.relname = :table
                """), {"schema": schema, "table": table}).one()
                assert tuple(rls) == (True, True)

                conn.execute(text("""
                    DO $$ BEGIN
                      IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'catalog_platform_mapping_runtime') THEN
                        CREATE ROLE catalog_platform_mapping_runtime NOLOGIN NOSUPERUSER NOBYPASSRLS;
                      END IF;
                    END $$
                """))
                conn.execute(text(f'GRANT USAGE ON SCHEMA {schema} TO catalog_platform_mapping_runtime'))
                conn.execute(text(
                    f'GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO catalog_platform_mapping_runtime'))
                conn.execute(text("SET LOCAL ROLE catalog_platform_mapping_runtime"))
                conn.execute(text("SELECT set_config('app.is_service', 'false', true)"))
                conn.execute(text("SELECT set_config('app.tenant_id', 'platform', true)"))
                conn.execute(text("""
                    INSERT INTO platform_category_mappings
                    (id, tenant_id, platform_category_id, merchant_tenant_id,
                     merchant_category_id, created_by, created_at, updated_at)
                    VALUES
                    ('platform-map', 'platform', 'platform-category', 'merchant-a',
                     'merchant-category-a', 'curator', now(), now())
                """))
                conn.execute(text("RESET ROLE"))
                conn.execute(text(f"CREATE ROLE {role} NOSUPERUSER NOBYPASSRLS"))
                conn.execute(text(f"GRANT USAGE ON SCHEMA {schema} TO {role}"))
                conn.execute(text(
                    f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO {role}"))
                conn.execute(text(f"SET LOCAL ROLE {role}"))
                conn.execute(text("SELECT set_config('app.is_service', 'false', true)"))

                conn.execute(text("SELECT set_config('app.tenant_id', '', true)"))
                assert conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0

                conn.execute(text("SELECT set_config('app.tenant_id', 'platform', true)"))
                assert conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0

                conn.execute(text("SELECT set_config('app.tenant_id', 'merchant-a', true)"))
                assert conn.scalar(text(f"SELECT count(*) FROM {table}")) == 0
                assert conn.execute(text(
                    f"DELETE FROM {table} WHERE id = 'platform-map'")).rowcount == 0
                with conn.begin_nested() as savepoint:
                    with pytest.raises(Exception, match="row-level security"):
                        conn.execute(text("""
                            INSERT INTO platform_category_mappings
                            (id, tenant_id, platform_category_id, merchant_tenant_id,
                             merchant_category_id, created_by, created_at, updated_at)
                            VALUES
                            ('merchant-forgery', 'platform', 'platform-category',
                             'merchant-a', 'merchant-category-forgery', 'merchant', now(), now())
                        """))
                    savepoint.rollback()
                conn.execute(text("RESET ROLE"))
                conn.execute(text("SET LOCAL ROLE catalog_platform_mapping_runtime"))
                conn.execute(text("SELECT set_config('app.tenant_id', 'platform', true)"))
                assert conn.scalar(text(f"SELECT count(*) FROM {table}")) == 1
                conn.execute(text("""
                    INSERT INTO platform_category_mappings
                    (id, tenant_id, platform_category_id, merchant_tenant_id,
                     merchant_category_id, created_by, created_at, updated_at)
                    VALUES
                    ('platform-map-2', 'platform', 'platform-category', 'merchant-b',
                     'merchant-category-b', 'curator', now(), now())
                """))
            finally:
                tx.rollback()
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_platform_category_mapping_api_rejects_ordinary_merchant(client):
    from test_shop_catalog import _register

    _, merchant = await _register(
        client, "category-mapping-merchant@example.com", "category-mapping-merchant")
    response = await client.put("/v1/shop/marketplace/platform-category-mappings",
                                headers=merchant, json={
        "platform_category_id": "platform-category",
        "merchant_shop": "merchant",
        "merchant_category_id": "merchant-category",
    })
    assert response.status_code == 403
