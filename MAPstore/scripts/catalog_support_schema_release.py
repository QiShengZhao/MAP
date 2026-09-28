"""Owner-scoped Catalog/Support schema bootstrap owned by Commerce.

This replaces the Shop Compose dependency on Thor's migration image. It only
accepts Catalog and Support admin URLs, creates Commerce-owned tables, applies
owner-scoped RLS/grants, and verifies exact table ownership. It never copies,
prunes, or reads application rows from another database.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from sqlalchemy import CheckConstraint, inspect, text  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402
from sqlalchemy.schema import AddConstraint, CreateIndex, CreateTable  # noqa: E402

from MAPstore.core.db_base import Base  # noqa: E402
from MAPstore.core.db_bindings import CATALOG, SUPPORT, tables_of  # noqa: E402
from MAPstore.core.owned_schema import apply_owner_scoped_rls, runtime_role_issues  # noqa: E402
from MAPstore.services.shop_catalog.schema_security import (  # noqa: E402
    apply_category_mapping_security,
    apply_public_catalog_upgrade,
    apply_search_upgrade,
    category_mapping_security_issues,
    harden_category_mapping_grants,
    public_catalog_schema_issues,
    search_schema_issues,
)

# Import all Commerce models so SQLAlchemy can resolve same-domain FKs in its
# sorted table graph. These modules register no Thor/Agent-owned tables.
from MAPstore.backend.domain import (  # noqa: F401,E402
    c4_product_model, c5_storefront_models, c6_ugc_models, catalog_models,
    commerce_order_models, content_product_models, d3_inventory_integrity, d4_openapi_models,
    d6_data_transfer, e1_notifications, e2_customers, e3_b2b, e4_apac,
    erp_models, fulfillment_saga_models, marketing_models, order_event_models,
    order_models, support_models, seller_models, management_audit_models,
)


class SchemaReleaseError(RuntimeError):
    """A fail-closed ownership, configuration, or schema error."""


_URL_ENV = {CATALOG: "CATALOG_DATABASE_ADMIN_URL",
            SUPPORT: "SUPPORT_DATABASE_ADMIN_URL"}
_RUNTIME_ROLE = {CATALOG: "catalog_runtime", SUPPORT: "support_runtime"}
_TRANSITIONAL_LEGACY_TABLES = {
    # This Thor analytics table can remain in a pre-split Support database
    # until the explicit Thor data-copy/cutover release completes. Commerce
    # never loads its rows, grants it, or changes its schema here.
    SUPPORT: frozenset({"report_subscriptions"}),
}
_FORBIDDEN_ENV = (
    "DATABASE_URL", "DATABASE_ADMIN_URL", "AGENT_CONTROL_DATABASE_URL",
    "AGENT_CONTROL_DATABASE_ADMIN_URL", "CATALOG_DATABASE_URL",
    "SUPPORT_DATABASE_URL", "ORDER_DATABASE_URL",
    "ORDER_DATABASE_ADMIN_URL", "ERP_DATABASE_URL", "ERP_DATABASE_ADMIN_URL",
)
_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")


def _identity(value: str) -> tuple[str, str, int | None, str]:
    try:
        url = make_url(value)
    except Exception as exc:  # noqa: BLE001
        raise SchemaReleaseError("invalid Commerce database admin URL") from exc
    if url.get_backend_name() != "postgresql" or not url.host or not url.database:
        raise SchemaReleaseError("dedicated Commerce PostgreSQL admin URL required")
    return url.get_backend_name(), url.host, url.port, url.database


def load_targets() -> tuple[tuple[str, str], ...]:
    for name in _FORBIDDEN_ENV:
        if os.environ.get(name, "").strip():
            raise SchemaReleaseError(f"{name} must be empty for Commerce schema release")
    if os.environ.get("DB_ALLOW_SHARED_FALLBACK", "false").strip().lower() not in {
            "", "0", "false", "no", "off"}:
        raise SchemaReleaseError("DB_ALLOW_SHARED_FALLBACK must be false")
    targets = []
    for domain, variable in _URL_ENV.items():
        value = os.environ.get(variable, "").strip()
        if not value:
            raise SchemaReleaseError(f"dedicated {variable} is required")
        targets.append((domain, value))
    identities: dict[tuple[str, str, int | None, str], str] = {}
    for domain, value in targets:
        identity = _identity(value)
        if identity in identities:
            raise SchemaReleaseError(
                f"{identities[identity]} and {domain} resolve to the same physical database")
        identities[identity] = domain
    return tuple(targets)


def _owned_tables(domain: str):
    names = tables_of(domain)
    missing = [name for name in names if name not in Base.metadata.tables]
    if missing:
        raise SchemaReleaseError(f"{domain}: Commerce metadata missing {sorted(missing)}")
    return names


def unexpected_extra_tables(domain: str, actual: set[str]) -> tuple[str, ...]:
    """Reject foreign objects except the explicit no-touch legacy exception."""
    expected = set(_owned_tables(domain))
    allowed = _TRANSITIONAL_LEGACY_TABLES.get(domain, frozenset()) | {"alembic_version"}
    return tuple(sorted(set(actual) - expected - allowed))


def _column_default(column):
    default = column.default
    if default is None:
        return None, False
    value = default.arg
    if callable(value):
        value = value(None)
    return value, True


async def _add_missing_column(conn, table, column) -> None:
    table_name, column_name = table.name, column.name
    if not _IDENTIFIER.fullmatch(table_name) or not _IDENTIFIER.fullmatch(column_name):
        raise SchemaReleaseError("unsafe Commerce model identifier")
    ddl = column.type.compile(dialect=conn.dialect)
    await conn.execute(text(
        f'ALTER TABLE "{table_name}" ADD COLUMN IF NOT EXISTS "{column_name}" {ddl}'))
    if column.nullable:
        return
    value, has_default = _column_default(column)
    if has_default:
        await conn.execute(table.update().where(column.is_(None)).values({column_name: value}))
    else:
        count = int(await conn.scalar(text(
            f'SELECT COUNT(*) FROM "{table_name}" WHERE "{column_name}" IS NULL')) or 0)
        if count:
            raise SchemaReleaseError(
                f"{table_name}.{column_name} has {count} NULL rows and no model default")
    if conn.dialect.name == "postgresql":
        await conn.execute(text(
            f'ALTER TABLE "{table_name}" ALTER COLUMN "{column_name}" SET NOT NULL'))


async def _require_runtime_roles(conn, domain: str) -> None:
    roles = [_RUNTIME_ROLE[domain]]
    if domain == CATALOG:
        roles.append("catalog_platform_mapping_runtime")
    issues = await runtime_role_issues(conn, roles)
    if issues:
        raise SchemaReleaseError(f"unsafe runtime roles: {issues}")


async def _bootstrap(conn, domain: str) -> None:
    owned = set(_owned_tables(domain))
    if conn.dialect.name != "postgresql":
        raise SchemaReleaseError("Catalog/Support bootstrap requires PostgreSQL")
    from MAPstore.scripts.commerce_migrate import verify_owner_policy_security
    issues = await verify_owner_policy_security(conn, domain, allow_missing_tables=True)
    if issues:
        raise SchemaReleaseError(f"{domain}: pre-mutation policy/runtime security failed: {issues}")
    await conn.execute(text("SET LOCAL app.is_service = 'true'"))
    await _require_runtime_roles(conn, domain)
    # Preserve FK ordering while omitting references that cross physical DBs.
    ordered = [table for table in Base.metadata.sorted_tables if table.name in owned]
    for table in ordered:
        existing = set(await conn.run_sync(lambda c: inspect(c).get_table_names()))
        local_fks = [fk for fk in table.foreign_key_constraints
                     if fk.referred_table.name in owned]
        await conn.execute(CreateTable(
            table, if_not_exists=True,
            include_foreign_key_constraints=local_fks))
        if table.name in existing:
            columns = set(await conn.run_sync(
                lambda c: {item["name"] for item in inspect(c).get_columns(table.name)}))
            for column in table.columns:
                if column.name not in columns:
                    await _add_missing_column(conn, table, column)
        indexes = set(await conn.run_sync(
            lambda c: {item["name"] for item in inspect(c).get_indexes(table.name)}))
        for index in table.indexes:
            if index.name and index.name not in indexes:
                await conn.execute(CreateIndex(index, if_not_exists=True))
        known_checks = set(await conn.run_sync(lambda c: {
            item.get("name") for item in inspect(c).get_check_constraints(table.name)}))
        for constraint in table.constraints:
            if (isinstance(constraint, CheckConstraint) and constraint.name
                    and constraint.name not in known_checks):
                await conn.execute(AddConstraint(constraint))
                known_checks.add(constraint.name)

    if domain == CATALOG:
        await conn.run_sync(apply_search_upgrade)
        await conn.run_sync(apply_public_catalog_upgrade)
        await conn.run_sync(apply_category_mapping_security)

    tenant_tables = tuple(name for name in _owned_tables(domain)
                          if "tenant_id" in Base.metadata.tables[name].c)
    if domain == CATALOG and "platform_category_mappings" in tenant_tables:
        tenant_tables = tuple(name for name in tenant_tables
                              if name != "platform_category_mappings")
    await apply_owner_scoped_rls(conn, tenant_tables)
    if domain == CATALOG:
        await conn.run_sync(harden_category_mapping_grants)
    role = _RUNTIME_ROLE[domain]
    await conn.execute(text(f'GRANT USAGE ON SCHEMA public TO "{role}"'))
    for name in sorted(owned):
        if not _IDENTIFIER.fullmatch(name):
            raise SchemaReleaseError(f"unsafe Commerce table identifier: {name}")
        if domain == CATALOG and name == "platform_category_mappings":
            await conn.execute(text(f'GRANT SELECT ON TABLE "{name}" TO "{role}"'))
        else:
            await conn.execute(text(
                f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE "{name}" TO "{role}"'))
    from MAPstore.core.audit_storage import harden_audit_grants
    await harden_audit_grants(conn, domain)


async def _verify(conn, domain: str) -> list[str]:
    from MAPstore.scripts.commerce_migrate import verify_owner_policy_security
    # Validate role identities before any privilege function takes their names;
    # a deleted role must yield a gate failure, not abort the catalog query.
    security_issues = await verify_owner_policy_security(conn, domain)
    if security_issues:
        return security_issues
    expected = set(_owned_tables(domain))
    actual = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
    issues = [f"missing tables: {sorted(expected - actual)}"] if expected - actual else []
    from MAPstore.core.audit_storage import audit_storage_issues
    issues.extend(await audit_storage_issues(conn, domain))
    extras = unexpected_extra_tables(domain, actual)
    if extras:
        issues.append(f"unowned tables present: {list(extras)}")
    if "alembic_version" in actual:
        from alembic.script import ScriptDirectory
        from MAPstore.scripts.commerce_migrate import _config_for
        expected_head = ScriptDirectory.from_config(_config_for(domain)).get_current_head()
        actual_heads = tuple((await conn.execute(text("SELECT version_num FROM public.alembic_version"))).scalars())
        if actual_heads != (expected_head,):
            issues.append("owner migration history is not at the expected head")
    if domain == CATALOG:
        issues.extend(await conn.run_sync(search_schema_issues))
        issues.extend(await conn.run_sync(public_catalog_schema_issues))
        issues.extend(await conn.run_sync(category_mapping_security_issues))
    return sorted(set(issues))


async def run(apply: bool) -> None:
    targets = load_targets()
    for domain, url in targets:
        engine = create_async_engine(url)
        try:
            async with engine.begin() as conn:
                if not apply:
                    await conn.execute(text("SET TRANSACTION READ ONLY"))
                await conn.execute(text("SET LOCAL lock_timeout = '10s'"))
                await conn.execute(text("SET LOCAL statement_timeout = '120s'"))
                await conn.execute(text("SELECT pg_advisory_xact_lock(74197)"))
                if apply:
                    await _bootstrap(conn, domain)
                issues = await _verify(conn, domain)
                if issues:
                    raise SchemaReleaseError(f"{domain} schema verification failed: {issues}")
                print(f"{domain}: Commerce-owned schema verified ({len(_owned_tables(domain))} tables)")
        finally:
            await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("apply-and-verify", "verify"))
    args = parser.parse_args()
    try:
        asyncio.run(run(apply=args.mode == "apply-and-verify"))
    except Exception as exc:  # noqa: BLE001
        print(f"Commerce Catalog/Support schema release blocked: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
