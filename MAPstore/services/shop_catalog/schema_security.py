"""Commerce-owned PostgreSQL schema and policy helpers for Catalog."""
from __future__ import annotations

import json
from contextlib import asynccontextmanager

from fastapi import HTTPException
from sqlalchemy import inspect, text


_SEARCH_VECTOR_SQL = """
ALTER TABLE products ADD COLUMN search_vector tsvector
GENERATED ALWAYS AS (
  to_tsvector(
    'simple'::regconfig,
    coalesce(name, '') || ' ' ||
    coalesce(description, '') || ' ' ||
    coalesce(tags::text, '')
  )
) STORED
"""
_SEARCH_INDEXES = {
    "ix_products_name_trgm": "CREATE INDEX IF NOT EXISTS ix_products_name_trgm ON products USING gin (name gin_trgm_ops)",
    "ix_products_description_trgm": "CREATE INDEX IF NOT EXISTS ix_products_description_trgm ON products USING gin (description gin_trgm_ops)",
    "ix_products_search_vector": "CREATE INDEX IF NOT EXISTS ix_products_search_vector ON products USING gin (search_vector)",
}
_PUBLIC_TABLES = {
    "products": "active IS TRUE",
    "product_variants": "active IS TRUE",
    "product_reviews": "status = 'published'",
}
_PUBLIC_POLICY = "marketplace_public_read"
_MAPPING_TABLE = "platform_category_mappings"
_MAPPING_RUNTIME = "catalog_runtime"
_MAPPING_WRITER = "catalog_platform_mapping_runtime"


def apply_search_upgrade(bind) -> None:
    if bind.dialect.name != "postgresql":
        return
    inspector = inspect(bind)
    if not inspector.has_table("products"):
        return
    bind.execute(text("CREATE EXTENSION IF NOT EXISTS pg_trgm"))
    indexes = {item["name"] for item in inspector.get_indexes("products")}
    for name in ("ix_products_name_trgm", "ix_products_description_trgm"):
        if name not in indexes:
            bind.execute(text(_SEARCH_INDEXES[name]))
    columns = {item["name"] for item in inspector.get_columns("products")}
    if "search_vector" not in columns:
        bind.execute(text(_SEARCH_VECTOR_SQL))
    indexes = {item["name"] for item in inspect(bind).get_indexes("products")}
    if "ix_products_search_vector" not in indexes:
        bind.execute(text(_SEARCH_INDEXES["ix_products_search_vector"]))


def search_schema_issues(bind) -> list[str]:
    if bind.dialect.name != "postgresql":
        return []
    inspector = inspect(bind)
    if not inspector.has_table("products"):
        return ["products table missing"]
    columns = {item["name"]: item for item in inspector.get_columns("products")}
    vector = columns.get("search_vector")
    issues = []
    if not vector or not vector.get("computed", {}).get("persisted"):
        issues.append("products.search_vector stored generated column missing")
    if not bind.scalar(text(
            "SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'pg_trgm')")):
        issues.append("pg_trgm extension missing")
    indexes = {item["name"] for item in inspector.get_indexes("products")}
    issues.extend(f"{name} missing" for name in _SEARCH_INDEXES if name not in indexes)
    return issues


def apply_public_catalog_upgrade(bind) -> None:
    if bind.dialect.name != "postgresql":
        return
    inspector = inspect(bind)
    for table, condition in _PUBLIC_TABLES.items():
        if inspector.has_table(table):
            bind.execute(text(f"DROP POLICY IF EXISTS {_PUBLIC_POLICY} ON {table}"))
            bind.execute(text(f"""
                CREATE POLICY {_PUBLIC_POLICY} ON {table} FOR SELECT USING (
                    {condition} AND
                    COALESCE(NULLIF(current_setting('app.public_seller_ids', true), ''), '[]')::jsonb ? tenant_id
                )
            """))


def public_catalog_schema_issues(bind) -> list[str]:
    if bind.dialect.name != "postgresql":
        return []
    rows = bind.execute(text("""
        SELECT tablename FROM pg_policies
        WHERE schemaname = current_schema() AND policyname = :policy AND cmd = 'SELECT'
    """), {"policy": _PUBLIC_POLICY}).scalars().all()
    return [f"{table}.{_PUBLIC_POLICY} missing"
            for table in _PUBLIC_TABLES if table not in rows]


@asynccontextmanager
async def public_catalog_scope(db, seller_ids):
    """Apply temporary public-read scope to platform-approved active sellers."""
    postgres = db.get_bind().dialect.name == "postgresql"
    previous = ""
    if postgres:
        connection = await db.connection()
        if await connection.run_sync(public_catalog_schema_issues):
            raise HTTPException(503, "marketplace catalog migration required")
        previous = await db.scalar(text(
            "SELECT current_setting('app.public_seller_ids', true)")) or ""
        await db.execute(text(
            "SELECT set_config('app.public_seller_ids', :ids, true)"),
            {"ids": json.dumps(sorted(set(seller_ids)))})
    try:
        yield
    except BaseException:
        if postgres:
            await db.rollback()
        raise
    else:
        if postgres:
            await db.execute(text(
                "SELECT set_config('app.public_seller_ids', :ids, true)"),
                {"ids": previous})


def apply_category_mapping_security(bind) -> None:
    """Restrict platform mappings to read-only Catalog and dedicated writer."""
    if bind.dialect.name != "postgresql" or not inspect(bind).has_table(_MAPPING_TABLE):
        return
    table = f'"{_MAPPING_TABLE}"'
    bind.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
    bind.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
    for policy in ("tenant_isolation", "platform_mapping_read", "platform_mapping_write"):
        bind.execute(text(f"DROP POLICY IF EXISTS {policy} ON {table}"))
    tenant_match = "tenant_id = current_setting('app.tenant_id', true)"
    bind.execute(text(
        f"CREATE POLICY platform_mapping_read ON {table} FOR SELECT USING "
        f"(current_user IN ('{_MAPPING_RUNTIME}', '{_MAPPING_WRITER}') AND {tenant_match})"))
    bind.execute(text(
        f"CREATE POLICY platform_mapping_write ON {table} FOR ALL USING "
        f"(current_user = '{_MAPPING_WRITER}' AND {tenant_match}) "
        f"WITH CHECK (current_user = '{_MAPPING_WRITER}' AND {tenant_match})"))


def harden_category_mapping_grants(bind) -> None:
    if bind.dialect.name != "postgresql" or not inspect(bind).has_table(_MAPPING_TABLE):
        return
    roles = set(bind.execute(text(
        "SELECT rolname FROM pg_roles WHERE rolname IN "
        "('catalog_runtime', 'catalog_platform_mapping_runtime')")).scalars())
    table = f'"{_MAPPING_TABLE}"'
    if _MAPPING_RUNTIME in roles:
        bind.execute(text(f"REVOKE INSERT, UPDATE, DELETE ON {table} FROM \"{_MAPPING_RUNTIME}\""))
        bind.execute(text(f"GRANT SELECT ON {table} TO \"{_MAPPING_RUNTIME}\""))
    if _MAPPING_WRITER in roles:
        bind.execute(text(f"GRANT USAGE ON SCHEMA public TO \"{_MAPPING_WRITER}\""))
        bind.execute(text(
            f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO \"{_MAPPING_WRITER}\""))


def category_mapping_security_issues(bind) -> list[str]:
    if bind.dialect.name != "postgresql" or not inspect(bind).has_table(_MAPPING_TABLE):
        return []
    row = bind.execute(text("""
        SELECT c.relrowsecurity, c.relforcerowsecurity,
               EXISTS (SELECT 1 FROM pg_policies p WHERE p.schemaname = n.nspname
                       AND p.tablename = c.relname AND p.policyname = 'platform_mapping_read'),
               EXISTS (SELECT 1 FROM pg_policies p WHERE p.schemaname = n.nspname
                       AND p.tablename = c.relname AND p.policyname = 'platform_mapping_write')
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = current_schema() AND c.relname = :table
    """), {"table": _MAPPING_TABLE}).one_or_none()
    return ([] if row is not None and all(row)
            else [f"{_MAPPING_TABLE}.platform_mapping_policy missing"])
