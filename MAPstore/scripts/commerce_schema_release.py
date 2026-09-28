"""Fail-closed schema release runner for the split Order and ERP databases.

This is intentionally *not* an Alembic wrapper.  The platform/Agent migration
chain has a different authority and must never be pointed at a commerce
database during an Order/ERP release.  This runner:

* accepts only dedicated ``*_DATABASE_ADMIN_URL`` values;
* has no ``DATABASE_URL`` fallback and rejects injected platform/Agent URLs;
* loads commerce model metadata only (never the ``agent`` package);
* bootstraps, hardens, grants and verifies only ORDER/ERP-owned tables;
* applies PostgreSQL RLS table-by-table from the ownership registry, never by
  discovering every tenant table in a legacy physical database; and
* never prunes, drops or reads rows from unmanaged legacy tables.

Use ``apply-and-verify`` for a release, or ``verify`` for its read-only
post-deploy gate.  ``--target order`` / ``--target erp`` supports a safe
single-owner rollout; the default targets both owners.
"""
from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable


COMMERCE_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY = COMMERCE_ROOT.parent
# Keep the Commerce package containing this release module first when the
# image also has a lightweight `/srv/MAPstore` tree.
sys.path.insert(0, str(REPOSITORY))

from sqlalchemy import (CheckConstraint, String, UniqueConstraint, bindparam, inspect, text)  # noqa: E402
from sqlalchemy.engine import make_url  # noqa: E402
from sqlalchemy.ext.asyncio import create_async_engine  # noqa: E402
from sqlalchemy.schema import AddConstraint, CreateIndex, CreateTable  # noqa: E402

from MAPstore.core.db_base import Base  # noqa: E402
from MAPstore.core.db_bindings import ERP, ORDER, tables_of  # noqa: E402
from MAPstore.core.owned_schema import apply_owner_scoped_rls  # noqa: E402
from MAPstore.backend.domain.t15_signal_outbox import T15SignalOutbox  # noqa: F401,E402

# Register only commerce model metadata.  Do not import app.domain (its package
# initializer registers platform/Agent authority models) or the ``agent``
# package.  Some catalog tables are loaded only to resolve cross-domain FK
# metadata; the explicit T15 import above registers the ERP-owned signal
# outbox without importing platform/Agent authority.  This runner never emits
# catalog DDL.
from MAPstore.backend.domain import (  # noqa: F401,E402
    c4_product_model, c5_storefront_models, c6_ugc_models, catalog_models,
    commerce_order_models, content_product_models, d3_inventory_integrity, d4_openapi_models,
    d6_data_transfer, e1_notifications, e2_customers, e3_b2b, e4_apac,
    erp_models, fulfillment_saga_models, marketing_models, order_event_models,
    order_models, support_models, seller_models, management_audit_models,
)


class CommerceSchemaReleaseError(RuntimeError):
    """A configuration or schema condition which must block this release."""


_DOMAIN_ENV = {
    ORDER: "ORDER_DATABASE_ADMIN_URL",
    ERP: "ERP_DATABASE_ADMIN_URL",
}
_RUNTIME_ROLE = {
    ORDER: "order_runtime",
    ERP: "erp_runtime",
}
# ``TABLE_DB`` is the broad vertical-database registry, not a release
# authority registry.  The ERP physical database still carries these legacy
# Agent execution tables during the product decoupling.  They remain mapped to
# ERP so existing Agent-side maintenance can keep its historical route, but an
# ecommerce-only release must never create, alter, grant, verify, or rewrite
# their RLS.  Keep this exclusion local to this runner rather than silently
# changing the global ownership registry.
_COMMERCE_RELEASE_EXCLUDED_PREFIXES = ("erp_agent_",)
_STOREFRONT_PUBLICATION_TABLES = frozenset({
    "erp_storefront_page_drafts", "erp_storefront_page_releases",
    "erp_storefront_publication_schedules", "erp_storefront_previews",
})
# Adding a uniqueness invariant to a large populated table needs an explicit
# online-index rollout, not a surprise access-exclusive release transaction.
# Small existing commerce tables may be reconciled only after a duplicate
# preflight; any ambiguity blocks the owner transaction before it commits.
_AUTO_UNIQUE_CONSTRAINT_MAX_ROWS = 10_000
_FORBIDDEN_CONNECTION_ENV = (
    "DATABASE_URL",
    "DATABASE_ADMIN_URL",
    "AGENT_CONTROL_DATABASE_URL",
    "AGENT_CONTROL_DATABASE_ADMIN_URL",
    "CATALOG_DATABASE_URL",
    "CATALOG_DATABASE_ADMIN_URL",
    "SUPPORT_DATABASE_URL",
    "SUPPORT_DATABASE_ADMIN_URL",
    "ORDER_DATABASE_URL",
    "ERP_DATABASE_URL",
)


def commerce_release_tables(domain: str) -> tuple[str, ...]:
    """Return the tables an ecommerce release is explicitly allowed to touch.

    The physical ERP database can contain legacy ``erp_agent_*`` tables.  They
    are deliberately reported as unmanaged legacy objects instead of being
    inferred from the schema or treated as an ERP release target.  Every DDL,
    RLS, runtime-grant and verification path in this module derives from this
    one selector.
    """
    registry_tables = tables_of(domain)
    if domain not in _DOMAIN_ENV:
        raise CommerceSchemaReleaseError(
            f"unsupported commerce target {domain!r}")
    if domain == ERP and not _STOREFRONT_PUBLICATION_TABLES <= set(registry_tables):
        raise CommerceSchemaReleaseError(
            "erp: storefront publication tables are missing from TABLE_DB")
    return tuple(
        name for name in registry_tables
        if not name.startswith(_COMMERCE_RELEASE_EXCLUDED_PREFIXES)
    )


@dataclass(frozen=True)
class ReleaseTarget:
    domain: str
    admin_url: str

    @property
    def runtime_role(self) -> str:
        return _RUNTIME_ROLE[self.domain]

    @property
    def tables(self) -> tuple[str, ...]:
        return commerce_release_tables(self.domain)

    @property
    def tenant_tables(self) -> tuple[str, ...]:
        missing = [name for name in self.tables if name not in Base.metadata.tables]
        if missing:
            raise CommerceSchemaReleaseError(
                f"{self.domain}: model metadata is missing {sorted(missing)}")
        return tuple(name for name in self.tables
                     if "tenant_id" in Base.metadata.tables[name].c)


def _configured(value: str | None) -> bool:
    return bool(value and value.strip())


def _normalise_selected(selected: Iterable[str]) -> tuple[str, ...]:
    values = tuple(selected)
    if not values or "all" in values:
        if len(set(values)) > 1 and "all" in values:
            raise CommerceSchemaReleaseError(
                "--target all cannot be combined with another target")
        return (ORDER, ERP)
    invalid = sorted(set(values) - {ORDER, ERP})
    if invalid:
        raise CommerceSchemaReleaseError(f"unsupported commerce target(s): {invalid}")
    return tuple(domain for domain in (ORDER, ERP) if domain in values)


def _url_identity(url: str) -> tuple[str, str, int | None, str]:
    """Return a secret-free physical database identity for collision checks."""
    try:
        parsed = make_url(url)
    except Exception as exc:  # noqa: BLE001
        raise CommerceSchemaReleaseError("invalid database admin URL") from exc
    if parsed.get_backend_name() != "postgresql":
        raise CommerceSchemaReleaseError(
            "commerce schema release requires PostgreSQL admin URLs")
    if not parsed.host or not parsed.database:
        raise CommerceSchemaReleaseError(
            "commerce database admin URL must name host and database")
    return (parsed.get_backend_name(), parsed.host, parsed.port, parsed.database)


def load_targets(selected: Iterable[str]) -> tuple[ReleaseTarget, ...]:
    """Read a narrowly scoped, fail-closed target list from the environment."""
    for name in _FORBIDDEN_CONNECTION_ENV:
        if _configured(os.environ.get(name)):
            raise CommerceSchemaReleaseError(
                f"{name} must be empty: release runner accepts admin URLs only")
    fallback = os.environ.get("DB_ALLOW_SHARED_FALLBACK", "false").strip().lower()
    if fallback not in {"", "0", "false", "no", "off"}:
        raise CommerceSchemaReleaseError(
            "DB_ALLOW_SHARED_FALLBACK must be false for commerce schema release")

    targets = []
    for domain in _normalise_selected(selected):
        variable = _DOMAIN_ENV[domain]
        value = os.environ.get(variable, "").strip()
        if not value:
            raise CommerceSchemaReleaseError(f"{variable} is required")
        _url_identity(value)
        targets.append(ReleaseTarget(domain=domain, admin_url=value))

    identities: dict[tuple[str, str, int | None, str], str] = {}
    for target in targets:
        identity = _url_identity(target.admin_url)
        previous = identities.get(identity)
        if previous:
            raise CommerceSchemaReleaseError(
                f"{previous} and {target.domain} resolve to the same physical database")
        identities[identity] = target.domain
    return tuple(targets)


def _release_foreign_keys(table, owned_tables: set[str]):
    """Include only FKs whose referenced table is in this release scope.

    ``TABLE_DB`` alone is insufficient: it intentionally still routes legacy
    ``erp_agent_*`` objects to the ERP physical database.  Emitting an FK to
    one of those excluded tables would make the commerce release mutate or
    depend on Agent schema indirectly.
    """
    return [fk for fk in table.foreign_key_constraints
            if fk.referred_table.name in owned_tables]


def _model_default(column):
    default = column.default
    if default is None:
        return None, False
    value = default.arg
    if callable(value):
        value = value(None)
    return value, True


_SQL_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")


def _quoted_identifier(value: str) -> str:
    """Quote one static model identifier after a defensive shape check."""
    if not _SQL_IDENTIFIER.fullmatch(value):
        raise CommerceSchemaReleaseError(f"unsafe model identifier {value!r}")
    return f'"{value}"'


def _unique_columns(constraint: UniqueConstraint) -> tuple[str, ...]:
    return tuple(column.name for column in constraint.columns)


def _has_unique_invariant(
    constraint_names: set[str], indexes: Iterable[dict],
    constraint: UniqueConstraint,
) -> bool:
    """Return whether a full-table named/model-equivalent unique index exists.

    Historic Alembic revision ``0153`` created the checkout key as a named
    unique *index*, while current model metadata expresses the same invariant
    as ``UniqueConstraint``.  PostgreSQL enforces both equally.  A partial or
    expression index does not cover the full invariant and is deliberately not
    accepted here.
    """
    if constraint.name and constraint.name in constraint_names:
        return True
    expected = _unique_columns(constraint)
    for index in indexes:
        if not index.get("unique"):
            continue
        if tuple(index.get("column_names") or ()) != expected:
            continue
        options = index.get("dialect_options") or {}
        if options.get("postgresql_where"):
            continue
        return True
    return False


async def _add_small_table_unique_constraint(conn, table,
                                              constraint: UniqueConstraint) -> None:
    """Safely add one missing full-table unique invariant on a small table.

    This function never repairs, deletes, merges or invents business rows.
    It accepts only a bounded table with no duplicate non-NULL key tuple;
    PostgreSQL's normal UNIQUE NULL semantics are preserved.  Larger tables
    remain a fail-closed online-migration task instead of taking an unplanned
    DDL lock during the commerce release.
    """
    table_name = _quoted_identifier(table.name)
    columns = _unique_columns(constraint)
    if not columns:
        raise CommerceSchemaReleaseError(
            f"{table.name}: unnamed unique invariant has no columns")
    quoted_columns = tuple(_quoted_identifier(column) for column in columns)
    count = int(await conn.scalar(text(
        f"SELECT COUNT(*) FROM {table_name}")) or 0)
    if count > _AUTO_UNIQUE_CONSTRAINT_MAX_ROWS:
        raise CommerceSchemaReleaseError(
            f"{table.name}: missing {constraint.name} on {count} rows exceeds "
            f"safe in-transaction limit {_AUTO_UNIQUE_CONSTRAINT_MAX_ROWS}; "
            "use a reviewed online unique-index migration")

    non_null = " AND ".join(f"{column} IS NOT NULL" for column in quoted_columns)
    grouped = ", ".join(quoted_columns)
    duplicate = await conn.scalar(text(
        f"SELECT 1 FROM {table_name} WHERE {non_null} "
        f"GROUP BY {grouped} HAVING COUNT(*) > 1 LIMIT 1"))
    if duplicate is not None:
        raise CommerceSchemaReleaseError(
            f"{table.name}: missing {constraint.name} has duplicate key data; "
            "release will not alter or deduplicate existing commerce rows")
    await conn.execute(AddConstraint(constraint))


async def _reconcile_unique_constraints(conn, table) -> None:
    """Add only proven-safe missing model uniqueness invariants on PostgreSQL."""
    if conn.dialect.name != "postgresql":
        return
    constraint_names = await conn.run_sync(lambda c: {
        item.get("name") for item in inspect(c).get_unique_constraints(table.name)
        if item.get("name")
    })
    indexes = await conn.run_sync(lambda c: list(inspect(c).get_indexes(table.name)))
    for constraint in table.constraints:
        if not isinstance(constraint, UniqueConstraint) or not constraint.name:
            continue
        if _has_unique_invariant(constraint_names, indexes, constraint):
            continue
        await _add_small_table_unique_constraint(conn, table, constraint)
        constraint_names.add(constraint.name)


async def _set_service_context(conn) -> None:
    if conn.dialect.name == "postgresql":
        await conn.execute(text("SET LOCAL app.is_service = 'true'"))


async def _add_missing_column(conn, table, column) -> None:
    """Safely add one mapped column to an existing owner table.

    The operation is additive only.  A required column with existing rows but
    no deterministic model default rejects the release rather than inventing
    a value for payment or fulfillment evidence.
    """
    table_name = table.name
    column_name = column.name
    ddl = column.type.compile(dialect=conn.dialect)
    if_missing = "" if conn.dialect.name == "sqlite" else "IF NOT EXISTS "
    await conn.execute(text(
        f'ALTER TABLE "{table_name}" ADD COLUMN {if_missing}'
        f'"{column_name}" {ddl}'))
    if column.nullable:
        return

    value, has_default = _model_default(column)
    if has_default:
        await conn.execute(table.update().where(column.is_(None)).values(
            {column_name: value}))
    else:
        null_rows = int(await conn.scalar(text(
            f'SELECT COUNT(*) FROM "{table_name}" '
            f'WHERE "{column_name}" IS NULL')) or 0)
        if null_rows:
            raise CommerceSchemaReleaseError(
                f"{table_name}.{column_name} is required but has no safe "
                f"default for {null_rows} existing rows")
    if conn.dialect.name == "postgresql":
        await conn.execute(text(
            f'ALTER TABLE "{table_name}" ALTER COLUMN '
            f'"{column_name}" SET NOT NULL'))


async def _bootstrap_owner(conn, target: ReleaseTarget) -> None:
    """Add only the selected owner's metadata, columns, indexes and CHECKs."""
    missing = [name for name in target.tables if name not in Base.metadata.tables]
    if missing:
        raise CommerceSchemaReleaseError(
            f"{target.domain}: model metadata is missing {sorted(missing)}")
    await _set_service_context(conn)
    owned = set(target.tables)
    ordered = [table for table in Base.metadata.sorted_tables if table.name in owned]
    if {table.name for table in ordered} != owned:
        raise CommerceSchemaReleaseError(
            f"{target.domain}: cannot derive complete FK-safe owner table order")

    for table in ordered:
        table_name = table.name
        existing = await conn.run_sync(
            lambda c: set(inspect(c).get_table_names()))
        await conn.execute(CreateTable(
            table,
            if_not_exists=True,
            include_foreign_key_constraints=_release_foreign_keys(table, owned),
        ))
        if table_name in existing:
            columns = await conn.run_sync(lambda c: {
                item["name"] for item in inspect(c).get_columns(table_name)
            })
            for column in table.columns:
                if column.name not in columns:
                    await _add_missing_column(conn, table, column)

        indexes = await conn.run_sync(lambda c: {
            item["name"] for item in inspect(c).get_indexes(table_name)
        })
        for index in table.indexes:
            if index.name and index.name not in indexes:
                await conn.execute(CreateIndex(index, if_not_exists=True))

        # Do not add UNIQUE/FK constraints to a populated legacy table
        # automatically: that needs an audited cleanup decision.  New receipt
        # tables receive them at CREATE TABLE time; verification below blocks a
        # release if an existing table lacks a model invariant.
        if conn.dialect.name != "sqlite":
            checks = await conn.run_sync(lambda c: {
                item.get("name") for item in
                inspect(c).get_check_constraints(table_name)
            })
            for constraint in table.constraints:
                if (isinstance(constraint, CheckConstraint)
                        and constraint.name
                        and constraint.name not in checks):
                    await conn.execute(AddConstraint(constraint))
            await _reconcile_unique_constraints(conn, table)


async def _grant_owner_runtime(conn, target: ReleaseTarget) -> None:
    """Grant only this owner's objects; never use schema-wide grants."""
    if conn.dialect.name != "postgresql":
        return
    role = target.runtime_role
    await conn.execute(text(f'GRANT USAGE ON SCHEMA public TO "{role}"'))
    for table in target.tables:
        await conn.execute(text(
            f'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE "{table}" '
            f'TO "{role}"'))
    from MAPstore.core.audit_storage import harden_audit_grants
    await harden_audit_grants(conn, target.domain)

    statement = text("""
        SELECT seq.relname
        FROM pg_class seq
        JOIN pg_namespace ns ON ns.oid = seq.relnamespace
        JOIN pg_depend dep ON dep.objid = seq.oid
        JOIN pg_class owner_table ON owner_table.oid = dep.refobjid
        JOIN pg_namespace owner_ns ON owner_ns.oid = owner_table.relnamespace
        WHERE seq.relkind = 'S'
          AND ns.nspname = 'public'
          AND owner_ns.nspname = 'public'
          AND owner_table.relname IN :table_names
          AND dep.deptype IN ('a', 'i')
    """).bindparams(bindparam("table_names", expanding=True))
    sequences = await conn.execute(statement, {"table_names": list(target.tables)})
    for (sequence_name,) in sequences:
        await conn.execute(text(
            f'GRANT USAGE, SELECT, UPDATE ON SEQUENCE "{sequence_name}" '
            f'TO "{role}"'))


async def _legacy_tables(conn, target: ReleaseTarget) -> tuple[str, ...]:
    """Report unmanaged tables without querying, pruning or changing them."""
    actual = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
    return tuple(sorted(actual - set(target.tables)))


async def _schema_contract_issues(conn, target: ReleaseTarget) -> list[str]:
    """Return missing owner schema invariants, never inspecting other tables."""
    actual = await conn.run_sync(lambda c: set(inspect(c).get_table_names()))
    issues: list[str] = []
    for table_name in target.tables:
        if table_name not in actual:
            issues.append(f"missing table {table_name}")
            continue
        table = Base.metadata.tables[table_name]
        columns = await conn.run_sync(lambda c: {
            item["name"] for item in inspect(c).get_columns(table_name)
        })
        missing_columns = sorted({column.name for column in table.columns} - columns)
        if missing_columns:
            issues.append(f"{table_name}: missing columns {missing_columns}")

        indexes = await conn.run_sync(lambda c: {
            item["name"] for item in inspect(c).get_indexes(table_name)
            if item.get("name")
        })
        expected_indexes = {index.name for index in table.indexes if index.name}
        missing_indexes = sorted(expected_indexes - indexes)
        if missing_indexes:
            issues.append(f"{table_name}: missing indexes {missing_indexes}")

        if conn.dialect.name == "postgresql":
            checks = await conn.run_sync(lambda c: {
                item.get("name") for item in inspect(c).get_check_constraints(table_name)
                if item.get("name")
            })
            expected_checks = {
                constraint.name for constraint in table.constraints
                if isinstance(constraint, CheckConstraint) and constraint.name
            }
            missing_checks = sorted(expected_checks - checks)
            if missing_checks:
                issues.append(f"{table_name}: missing checks {missing_checks}")

            uniques = await conn.run_sync(lambda c: {
                item.get("name") for item in inspect(c).get_unique_constraints(table_name)
                if item.get("name")
            })
            unique_indexes = await conn.run_sync(
                lambda c: list(inspect(c).get_indexes(table_name)))
            missing_uniques = sorted(
                constraint.name for constraint in table.constraints
                if isinstance(constraint, UniqueConstraint)
                and constraint.name
                and not _has_unique_invariant(uniques, unique_indexes, constraint)
            )
            if missing_uniques:
                issues.append(f"{table_name}: missing unique constraints {missing_uniques}")
    return issues


async def _runtime_role_issues(conn, target: ReleaseTarget) -> list[str]:
    """Verify the owner runtime role remains non-superuser/non-bypass RLS."""
    if conn.dialect.name != "postgresql":
        return []
    flags = await conn.execute(text("""
        SELECT rolsuper, rolbypassrls
        FROM pg_roles
        WHERE rolname = :role
    """), {"role": target.runtime_role})
    row = flags.one_or_none()
    if row is None:
        return [f"missing runtime role {target.runtime_role}"]
    issues = []
    if row[0] or row[1]:
        issues.append(f"runtime role {target.runtime_role} has elevated flags")

    privileges = text("""
        SELECT c.relname
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relkind = 'r'
          AND c.relname IN :table_names
          AND (NOT has_table_privilege(:role, c.oid, 'SELECT')
               OR NOT has_table_privilege(:role, c.oid, 'INSERT')
               OR (c.relname NOT IN :append_only_names
                   AND (NOT has_table_privilege(:role, c.oid, 'UPDATE')
                        OR NOT has_table_privilege(:role, c.oid, 'DELETE'))))
    """).bindparams(bindparam("table_names", expanding=True),
                      bindparam("append_only_names", expanding=True, type_=String()))
    from MAPstore.core.audit_storage import AUDIT_TABLES
    result = await conn.execute(privileges, {
        "role": target.runtime_role,
        "table_names": list(target.tables),
        "append_only_names": list(AUDIT_TABLES.get(target.domain, ())),
    })
    issues.extend(f"runtime role lacks DML on {row[0]}" for row in result)
    return issues


async def _receipt_hardening(conn, target: ReleaseTarget, *, apply: bool) -> dict:
    """Apply/verify the receipt-specific DB invariants supplied by the owner.

    The receipt module is deliberately commerce-only.  Keep the import local
    so this runner remains fail-closed if a release image omitted its source.
    """
    try:
        from MAPstore.backend.domain.receipt_storage_guards import (  # noqa: PLC0415
            apply_receipt_hardening, verify_receipt_hardening,
        )
    except ModuleNotFoundError as exc:
        raise CommerceSchemaReleaseError(
            "receipt storage hardening module is absent from release image") from exc
    if apply:
        await apply_receipt_hardening(conn, target.domain)
    result = await verify_receipt_hardening(conn, target.domain)
    if not result.get("ok", False):
        raise CommerceSchemaReleaseError(
            f"{target.domain}: receipt hardening incomplete: "
            f"{result.get('tables', [])}")
    return result


async def apply_target(target: ReleaseTarget) -> dict:
    """Run one owner bootstrap inside its own database transaction."""
    engine = create_async_engine(target.admin_url)
    try:
        async with engine.begin() as conn:
            from MAPstore.scripts.commerce_migrate import verify_owner_policy_security
            issues = await verify_owner_policy_security(
                conn, target.domain, table_names=target.tables, allow_missing_tables=True)
            if issues:
                raise CommerceSchemaReleaseError(
                    f"{target.domain}: pre-mutation policy/runtime security failed: {issues}")
            await _bootstrap_owner(conn, target)
            hardening = await _receipt_hardening(conn, target, apply=True)
            await apply_owner_scoped_rls(conn, target.tenant_tables)
            await _grant_owner_runtime(conn, target)
            issues = await _schema_contract_issues(conn, target)
            issues.extend(await verify_owner_policy_security(
                conn, target.domain, table_names=target.tables))
            issues.extend(await _runtime_role_issues(conn, target))
            from MAPstore.core.audit_storage import audit_storage_issues
            issues.extend(await audit_storage_issues(conn, target.domain))
            if issues:
                raise CommerceSchemaReleaseError(
                    f"{target.domain}: owner schema verification failed: {issues}")
            legacy = await _legacy_tables(conn, target)
            return {
                "domain": target.domain,
                "tables": len(target.tables),
                "tenant_tables": len(target.tenant_tables),
                "legacy_tables": legacy,
                "receipt_hardening": hardening,
            }
    finally:
        await engine.dispose()


async def verify_target(target: ReleaseTarget) -> dict:
    """Run a read-only owner schema/RLS/receipt verification gate."""
    engine = create_async_engine(target.admin_url)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            from MAPstore.scripts.commerce_migrate import verify_owner_policy_security
            issues = await _schema_contract_issues(conn, target)
            issues.extend(await verify_owner_policy_security(
                conn, target.domain, table_names=target.tables))
            issues.extend(await _runtime_role_issues(conn, target))
            from MAPstore.core.audit_storage import audit_storage_issues
            issues.extend(await audit_storage_issues(conn, target.domain))
            hardening = await _receipt_hardening(conn, target, apply=False)
            if issues:
                raise CommerceSchemaReleaseError(
                    f"{target.domain}: owner schema verification failed: {issues}")
            legacy = await _legacy_tables(conn, target)
            return {
                "domain": target.domain,
                "tables": len(target.tables),
                "tenant_tables": len(target.tenant_tables),
                "legacy_tables": legacy,
                "receipt_hardening": hardening,
            }
    finally:
        await engine.dispose()


def _print_report(phase: str, report: dict) -> None:
    legacy = report["legacy_tables"]
    print(
        f"[OK] {phase} {report['domain']}: "
        f"{report['tables']} owned tables, {report['tenant_tables']} tenant-RLS tables")
    if legacy:
        print(
            f"[INFO] {report['domain']}: {len(legacy)} unmanaged legacy table(s) "
            "were not inspected, granted, pruned or modified")


async def run(command: str, selected: Iterable[str]) -> int:
    targets = load_targets(selected)
    if command == "apply-and-verify":
        for target in targets:
            _print_report("apply", await apply_target(target))
        for target in targets:
            _print_report("verify", await verify_target(target))
        return 0
    if command == "verify":
        for target in targets:
            _print_report("verify", await verify_target(target))
        return 0
    raise CommerceSchemaReleaseError(f"unsupported command {command}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "command", choices=("apply-and-verify", "verify"),
        nargs="?", default="apply-and-verify",
    )
    parser.add_argument(
        "--target", choices=("all", ORDER, ERP), action="append", default=[],
        help="owner to release; default is both ORDER and ERP",
    )
    args = parser.parse_args()
    try:
        return asyncio.run(run(args.command, args.target))
    except CommerceSchemaReleaseError as exc:
        print(f"commerce schema release blocked: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
