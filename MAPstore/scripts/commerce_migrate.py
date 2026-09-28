"""Run versioned Alembic migrations for exactly one Commerce database owner."""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import dataclass
import os
from pathlib import Path
import sys
from typing import Mapping

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from MAPstore.core.db_bindings import CATALOG, ERP, ORDER, SUPPORT  # noqa: E402

_URLS = {
    CATALOG: "CATALOG_DATABASE_ADMIN_URL",
    SUPPORT: "SUPPORT_DATABASE_ADMIN_URL",
    ORDER: "ORDER_DATABASE_ADMIN_URL",
    ERP: "ERP_DATABASE_ADMIN_URL",
}
_GLOBAL_FORBIDDEN = (
    "DATABASE_URL", "DATABASE_ADMIN_URL", "AGENT_CONTROL_DATABASE_URL",
    "AGENT_CONTROL_DATABASE_ADMIN_URL", "THOR_PLATFORM_DATABASE_URL",
    "THOR_PLATFORM_DATABASE_ADMIN_URL", "COMMERCE_IDENTITY_DATABASE_URL",
    "COMMERCE_IDENTITY_DATABASE_ADMIN_URL", "CATALOG_DATABASE_URL",
    "SUPPORT_DATABASE_URL", "ORDER_DATABASE_URL", "ERP_DATABASE_URL",
)


@dataclass(frozen=True)
class MigrationTarget:
    domain: str
    url: str


def resolve_migration_target(environ: Mapping[str, str] | None = None) -> MigrationTarget:
    """Resolve one dedicated PostgreSQL admin URL; never infer/fallback owners."""
    environ = os.environ if environ is None else environ
    domain = str(environ.get("COMMERCE_MIGRATION_DOMAIN", "")).strip()
    if domain not in _URLS:
        raise ValueError("COMMERCE_MIGRATION_DOMAIN must name one Commerce owner")
    forbidden = [name for name in _GLOBAL_FORBIDDEN if environ.get(name, "").strip()]
    forbidden.extend(name for owner, name in _URLS.items()
                     if owner != domain and environ.get(name, "").strip())
    forbidden = sorted(set(forbidden) | {
        name for name, value in environ.items()
        if "DATABASE" in name and "URL" in name and value.strip()
        and name != _URLS[domain]
    })
    if forbidden:
        raise ValueError(f"migration process must not receive other database URLs: {forbidden}")
    shared = environ.get("DB_ALLOW_SHARED_FALLBACK", "false").strip().lower()
    if shared not in {"", "0", "false", "no", "off"}:
        raise ValueError("DB_ALLOW_SHARED_FALLBACK must be false")
    value = str(environ.get(_URLS[domain], "")).strip()
    if not value:
        raise ValueError(f"{_URLS[domain]} is required")
    try:
        parsed = make_url(value)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("invalid dedicated Commerce migration URL") from exc
    socket_host = parsed.query.get("host")
    explicit_socket = (isinstance(socket_host, str)
                       and Path(socket_host).is_absolute() and "," not in socket_host)
    if (parsed.get_backend_name() != "postgresql"
            or parsed.drivername != "postgresql+asyncpg"
            or not (parsed.host or explicit_socket) or not parsed.database):
        raise ValueError("Commerce migrations require a PostgreSQL asyncpg admin URL")
    return MigrationTarget(domain=domain, url=value)


def _config_for(domain: str) -> Config:
    if domain not in _URLS:
        raise ValueError(f"unsupported Commerce migration owner {domain!r}")
    migration_root = ROOT / "MAPstore" / "migrations"
    cfg = Config()
    cfg.set_main_option("script_location", str(migration_root))
    cfg.set_main_option("version_locations", str(migration_root / domain / "versions"))
    cfg.set_main_option("version_path_separator", "os")
    cfg.set_main_option("prepend_sys_path", str(ROOT))
    return cfg


def validate_existing_revision(
        objects: set[tuple[str, str]], current_revisions: tuple[str, ...], *,
        known_revisions: set[str], expected_tables: set[str] | None = None,
        actual_tables: set[str] | None = None) -> None:
    """Refuse legacy adoption; allow only empty DBs or known owner histories."""
    if not objects:
        return
    if ("public", "alembic_version") not in objects:
        raise ValueError(
            "database is non-empty but has no Commerce Alembic history; "
            "refusing implicit baseline adoption")
    if len(current_revisions) != 1:
        raise ValueError("Commerce Alembic database must have exactly one current revision")
    if current_revisions[0] not in known_revisions:
        raise ValueError("database revision is not part of this owner's migration history")
    if expected_tables is not None:
        missing = expected_tables - (actual_tables or set())
        if missing:
            raise ValueError(
                f"versioned Commerce database has incomplete owner schema; "
                f"missing tables: {sorted(missing)}")


def _schema_objects(inspector, schemas: list[str]) -> set[tuple[str, str]]:
    objects = set()
    for schema in schemas:
        for getter in (inspector.get_table_names,
                       inspector.get_view_names,
                       inspector.get_materialized_view_names,
                       inspector.get_sequence_names):
            objects.update((schema, name) for name in getter(schema=schema))
    return objects


def compare_owner_schema(connection, domain: str) -> list[str]:
    """Compare one live owner schema to its Commerce ORM metadata.

    Cross-database foreign keys are intentionally excluded because Commerce
    baselines do not create them. Catalog's generated search vector and its
    PostgreSQL-only GIN indexes are excluded from this ORM comparison; the
    migration preflight still needs a separate policy/search verification.
    """
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from sqlalchemy import JSON

    from MAPstore.scripts.commerce_migration_baselines import _owner_tables
    from MAPstore.scripts.commerce_schema_release import Base

    owned = set(_owner_tables()[domain])
    catalog_search_objects = {
        "ix_products_name_trgm",
        "ix_products_description_trgm",
        "ix_products_search_vector",
    } if domain == CATALOG else set()

    def include_object(obj, name, type_, reflected, compare_to, **kwargs):
        if type_ == "table":
            return name in owned
        parent = kwargs.get("parent_names", {}).get("table_name")
        if parent is None:
            parent = getattr(getattr(obj, "table", None), "name", None)
        if parent not in owned:
            return False
        if type_ == "column" and domain == CATALOG and (
                parent == "products" and name == "search_vector"):
            return False
        if type_ == "index" and name in catalog_search_objects:
            return False
        if type_ == "foreign_key_constraint":
            references = {
                element.target_fullname.rsplit(".", 1)[0].split(".")[-1]
                for element in obj.elements
            }
            return references <= owned
        return True

    def compare_default(context, inspected_column, metadata_column,
                        rendered_actual, metadata_default, rendered_expected):
        if connection.dialect.name != "postgresql" or not isinstance(metadata_column.type, JSON):
            return None  # Preserve Alembic's normal default gates, including SERIAL.
        from MAPstore.scripts._commerce_adoption import _pg_expression

        # PostgreSQL json has no equality operator. Compare parsed expressions
        # without executing defaults or weakening default-drift detection.
        cast = metadata_column.type.compile(dialect=connection.dialect)
        expected_sql = connection.dialect.ddl_compiler(
            connection.dialect, None).get_column_default_string(metadata_column)
        return (_pg_expression(connection, metadata_column.table, rendered_actual, cast)
                != _pg_expression(connection, metadata_column.table, expected_sql, cast))

    migration_context = MigrationContext.configure(
        connection,
        opts={
            "compare_type": True,
            "compare_server_default": compare_default,
            "include_object": include_object,
        },
    )
    return [str(difference) for difference in
            compare_metadata(migration_context, Base.metadata)]


async def verify_owner_policy_security(
        connection, domain: str, *, revision: str | None = None,
        table_names=None, allow_missing_tables: bool = False,
) -> list[str]:
    """Verify frozen revision policies and explicit owner runtime identities.

    An additive release may allow absent tables, never drift on existing ones.
    This guard contains no adoption or grant-repair operation.
    """
    from MAPstore.core.owned_schema import owner_scoped_rls_issues, runtime_role_issues
    from MAPstore.scripts.commerce_revision_schema import revision_metadata

    config = _config_for(domain)
    revision = revision or ScriptDirectory.from_config(config).get_current_head()
    metadata = revision_metadata(config, revision)
    names = set(metadata.tables) if table_names is None else set(table_names)
    if not names or not names <= set(metadata.tables):
        raise ValueError("policy verification requires frozen owner tables")
    roles = [domain + "_runtime"]
    if domain == CATALOG:
        roles.append("catalog_platform_mapping_runtime")
    issues = await runtime_role_issues(connection, roles)
    policies = {name: metadata.info.get("policies", {}).get(name, {}) for name in names}
    columns = {name: {column.name: column.type.compile(dialect=connection.dialect)
                      for column in metadata.tables[name].columns} for name in names}
    issues.extend(await owner_scoped_rls_issues(
        connection, names, expected_policies=policies, expected_columns=columns,
        allow_missing_tables=allow_missing_tables))
    return sorted(set(issues))


async def verify_owner_security(connection, domain: str) -> list[str]:
    """Verify exact RLS/runtime identities and database-only safety policies."""
    issues = await verify_owner_policy_security(connection, domain)

    if domain == CATALOG:
        from MAPstore.services.shop_catalog import schema_security

        for checker in (
                schema_security.search_schema_issues,
                schema_security.public_catalog_schema_issues,
                schema_security.category_mapping_security_issues):
            issues.extend(await connection.run_sync(checker))

    if domain in {ORDER, ERP}:
        from MAPstore.backend.domain.receipt_storage_guards import (
            verify_receipt_hardening,
        )

        hardening = await verify_receipt_hardening(connection, domain)
        if not hardening.get("ok", False):
            issues.append(
                f"{domain} receipt hardening incomplete: "
                f"{hardening.get('tables', [])}")
    if domain in {CATALOG, ORDER}:
        from MAPstore.scripts.commerce_audit_contract import audit_trigger_issues_sync

        # Grant hardening follows upgrade. Do not prevent a known head from
        # retrying that repair; trigger checks are required before migration.
        issues.extend(await connection.run_sync(
            lambda sync: audit_trigger_issues_sync(sync, domain)))
    return sorted(set(issues))


async def _preflight_upgrade(target: MigrationTarget, cfg: Config) -> None:
    """Allow empty databases or databases already on this Commerce history.

    Existing unversioned databases must use a separately audited adoption
    process; silently stamping a legacy schema is intentionally unsupported.
    """
    script = ScriptDirectory.from_config(cfg)
    heads = set(script.get_heads())
    from MAPstore.scripts.commerce_migration_baselines import _owner_tables

    engine = create_async_engine(target.url)
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SET TRANSACTION READ ONLY"))
            schemas = await conn.run_sync(lambda sync: [
                schema for schema in inspect(sync).get_schema_names()
                if schema == "public" or not schema.startswith("pg_")
                and schema != "information_schema"
            ])
            objects = await conn.run_sync(
                lambda sync: _schema_objects(inspect(sync), schemas))
            actual_tables = await conn.run_sync(
                lambda sync: set(inspect(sync).get_table_names(schema="public")))
            if not heads:
                raise ValueError(f"{target.domain} migration history has no head")
            if ("public", "alembic_version") not in objects:
                current = ()
            else:
                current = tuple((await conn.execute(text(
                    'SELECT version_num FROM public.alembic_version')))
                    .scalars().all())
            # Only a database already at head is compared with current ORM.
            # Earlier known revisions are reconciled against their frozen DDL.
            prior_contract = None
            if len(current) == 1 and current[0] not in heads:
                known = {revision.revision for revision in script.walk_revisions()}
                if current[0] in known:
                    from MAPstore.scripts.commerce_adopt import load_contract
                    prior_contract = load_contract(
                        target.domain, revision=current[0], config=cfg)
            validate_existing_revision(
                objects, current,
                known_revisions={revision.revision
                                 for revision in script.walk_revisions()},
                expected_tables=(set(prior_contract.metadata.tables) if prior_contract
                                 else set(_owner_tables()[target.domain])),
                actual_tables=actual_tables,
            )
            if current:
                policy_issues = await verify_owner_policy_security(
                    conn, target.domain, revision=current[0])
                if policy_issues:
                    raise ValueError(
                        "versioned Commerce database policy/runtime security checks failed: "
                        + str(policy_issues[:20]))
                if prior_contract is not None:
                    from MAPstore.scripts import _commerce_adoption

                    report = await conn.run_sync(
                        lambda sync: _commerce_adoption._inspect(
                            sync, prior_contract, hash_data=False))
                    if report["issues"]:
                        raise ValueError(
                            "known prior Commerce revision schema/security reconciliation failed: "
                            + str(report["issues"][:20]))
                    return
                differences = await conn.run_sync(
                    lambda sync: compare_owner_schema(sync, target.domain))
                if differences:
                    raise ValueError(
                        f"versioned Commerce schema differs from owner metadata: "
                        f"{differences[:20]}")
                security_issues = await verify_owner_security(conn, target.domain)
                if security_issues:
                    raise ValueError(
                        f"versioned Commerce database security checks failed: "
                        f"{security_issues[:20]}")
    finally:
        await engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("domain", choices=tuple(_URLS))
    parser.add_argument("command", choices=("upgrade", "current", "history"))
    parser.add_argument("--sql", action="store_true",
                        help="render an offline SQL script; requires an explicit owner URL")
    args = parser.parse_args()
    try:
        target = resolve_migration_target(os.environ)
        if target.domain != args.domain:
            raise ValueError("CLI owner and COMMERCE_MIGRATION_DOMAIN differ")
        cfg = _config_for(args.domain)
        if args.command == "upgrade":
            if not args.sql:
                asyncio.run(_preflight_upgrade(target, cfg))
            command.upgrade(cfg, "head", sql=args.sql)
        elif args.command == "current":
            if args.sql:
                raise ValueError("--sql is supported only for upgrade")
            command.current(cfg, verbose=True)
        else:
            if args.sql:
                raise ValueError("--sql is supported only for upgrade")
            command.history(cfg, verbose=True)
    except Exception as exc:  # noqa: BLE001
        print(f"Commerce {args.domain} migration blocked: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
