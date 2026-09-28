"""Inspect, verify, then explicitly adopt one restored Commerce owner DB.

Use COMMERCE_MIGRATION_DOMAIN and only that owner's *_DATABASE_ADMIN_URL.
Inspect/verify are read-only. Adoption requires a known legacy source snapshot,
an exact preserved-object manifest, a current runtime schema/data digest, local
backup artifact and explicit restore, source/target freeze and verify receipts.
This command never performs business DDL or reconciles business rows.
"""
from __future__ import annotations

import argparse
import importlib
import json
from pathlib import Path
import pkgutil
import sys

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from alembic.script import ScriptDirectory
from sqlalchemy import CheckConstraint, Column, Computed, Index
from sqlalchemy.dialects.postgresql import TSVECTOR

from MAPstore.scripts import _commerce_adoption as protocol
from MAPstore.scripts.commerce_migrate import _config_for, resolve_migration_target

Contract = protocol.Contract
LEGACY_SNAPSHOTS = protocol.LEGACY_SNAPSHOTS
digest = protocol.digest
file_digest = protocol.file_digest


def load_contract(owner, *, revision=None, config=None):
    from MAPstore.backend import domain
    from MAPstore.core.db_base import Base
    from MAPstore.scripts.commerce_migration_baselines import _owner_tables

    for module in pkgutil.iter_modules(domain.__path__):
        if module.name.endswith("_models") or module.name == "t15_signal_outbox":
            importlib.import_module("MAPstore.backend.domain." + module.name)
    names = _owner_tables().get(owner)
    if not names:
        raise ValueError("exactly one Commerce owner required")
    migration_config = config or _config_for(owner)
    if revision is not None:
        from MAPstore.scripts.commerce_revision_schema import revision_metadata
        metadata = revision_metadata(migration_config, revision)
        names = tuple(metadata.tables)
    else:
        metadata = protocol.owner_metadata(Base.metadata, names)
    policies, triggers, role_tables, extensions = {}, {}, {}, ()
    roles = (owner + "_runtime",)
    if owner == "catalog":
        from MAPstore.services.shop_catalog import schema_security as security
        from sqlalchemy import text

        products = metadata.tables["products"]
        if "search_vector" not in products.c:
            products.append_column(Column("search_vector", TSVECTOR(),
                Computed("to_tsvector('simple'::regconfig, coalesce(name, '') || ' ' || coalesce(description, '') || ' ' || coalesce(tags::text, ''))", persisted=True)))
        for name, column, ops in (
                ("ix_products_name_trgm", "name", {"name": "gin_trgm_ops"}),
                ("ix_products_description_trgm", "description", {"description": "gin_trgm_ops"}),
                ("ix_products_search_vector", "search_vector", {})):
            if name not in {index.name for index in products.indexes}:
                Index(name, products.c[column], postgresql_using="gin", postgresql_ops=ops)
        extensions = ("pg_trgm",)
        tenant = "(tenant_id = current_setting('app.tenant_id', true)) OR (current_setting('app.is_service', true) = 'true')"
        for table, condition in security._PUBLIC_TABLES.items():
            public = "(" + condition + ") AND (COALESCE(NULLIF(current_setting('app.public_seller_ids', true), ''), '[]')::jsonb ? tenant_id)"
            policies[table] = {
                "tenant_isolation": {"permissive": True, "roles": ["public"], "command": "ALL", "using": tenant, "check": tenant},
                "marketplace_public_read": {"permissive": True, "roles": ["public"], "command": "SELECT", "using": public, "check": None}}
        read = "(current_user = ANY (ARRAY['catalog_runtime'::name, 'catalog_platform_mapping_runtime'::name])) AND (tenant_id = current_setting('app.tenant_id', true))"
        write = "(current_user = 'catalog_platform_mapping_runtime'::name) AND (tenant_id = current_setting('app.tenant_id', true))"
        policies["platform_category_mappings"] = {
            "platform_mapping_read": {"permissive": True, "roles": ["public"], "command": "SELECT", "using": read, "check": None},
            "platform_mapping_write": {"permissive": True, "roles": ["public"], "command": "ALL", "using": write, "check": write}}
        roles = ("catalog_runtime", "catalog_platform_mapping_runtime")
        role_tables = {
            "catalog_runtime": {name: (("SELECT",) if name == "platform_category_mappings" else protocol._DATA_PRIVILEGES) for name in names},
            "catalog_platform_mapping_runtime": {"platform_category_mappings": protocol._DATA_PRIVILEGES}}
    if owner in ("order", "erp"):
        from MAPstore.backend.domain.receipt_storage_guards import _SPECS

        spec = _SPECS[owner]
        table = metadata.tables[spec["table"]]
        existing = {constraint.name for constraint in table.constraints}
        for name, sql in (*spec["portable_checks"], *spec["postgres_checks"]):
            if name not in existing:
                table.append_constraint(CheckConstraint(sql, name=name))
        triggers[spec["table"]] = {spec["trigger"]: {
            "enabled": "O", "type": 27, "function_name": spec["function"],
            "function_schema": "public", "security_definer": False,
            "function_body": spec["function_sql"]().split("$$")[1].strip()}}
    from MAPstore.core.audit_storage import AUDIT_TABLES
    from MAPstore.scripts.commerce_audit_contract import AUDIT_PRIVILEGES, audit_triggers

    triggers.update(audit_triggers(owner, metadata.tables))
    runtime_role = owner + "_runtime"
    for table in AUDIT_TABLES.get(owner, ()):
        if table in metadata.tables:
            grants = role_tables.setdefault(runtime_role, {
                name: protocol._DATA_PRIVILEGES for name in names})
            grants[table] = AUDIT_PRIVILEGES
    if revision is not None:
        # Security/search expectations come from this exact frozen revision.
        # Receipt hardening remains an independent, mandatory money-safety gate.
        policies = {name: metadata.info.get("policies", {}).get(name, {})
                    for name in metadata.tables}
        triggers.update(metadata.info.get("triggers", {}))
        extensions = tuple(sorted(set(metadata.info.get("extensions", ()))))
    heads = ScriptDirectory.from_config(migration_config).get_heads()
    if len(heads) != 1:
        raise ValueError("Commerce adoption requires exactly one owner migration head")
    return Contract(owner=owner, metadata=metadata, target_revision=revision or heads[0],
                    runtime_roles=roles, policies=policies, role_tables=role_tables,
                    required_extensions=extensions, required_triggers=triggers)

def inspect_database(url, *, owner=None, contract=None):
    return protocol.inspect_database(url, contract=contract or load_contract(owner))


def verify_database(url, manifest, backup, restore, freeze, *, owner=None, contract=None):
    return protocol.verify_database(url, manifest, backup, restore, freeze,
                                    contract=contract or load_contract(owner))


def adopt_database(url, manifest, backup, restore, freeze, certificate, *, owner=None, contract=None):
    return protocol.adopt_database(url, manifest, backup, restore, freeze, certificate,
                                   contract=contract or load_contract(owner))


def _json(path):
    value = json.loads(Path(path).read_text())
    if not isinstance(value, dict):
        raise ValueError("evidence document must be a JSON object")
    return value


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("owner", choices=("catalog", "support", "order", "erp"))
    parser.add_argument("stage", choices=("inspect", "verify", "adopt"))
    parser.add_argument("--manifest")
    parser.add_argument("--backup-receipt")
    parser.add_argument("--restore-receipt")
    parser.add_argument("--freeze-receipt")
    parser.add_argument("--verification")
    args = parser.parse_args()
    try:
        target = resolve_migration_target()
        owner, url = args.owner, target.url
        if target.domain != owner:
            raise ValueError("CLI owner and COMMERCE_MIGRATION_DOMAIN differ")
        if args.stage == "inspect":
            result = inspect_database(url, owner=owner)
        else:
            paths = (args.manifest, args.backup_receipt, args.restore_receipt, args.freeze_receipt)
            if any(not path for path in paths):
                raise ValueError("manifest, backup, restore and source/target freeze receipts are required")
            evidence = tuple(_json(path) for path in paths)
            if args.stage == "verify":
                result = verify_database(url, *evidence, owner=owner)
            else:
                if not args.verification:
                    raise ValueError("adopt requires the separate verify certificate")
                result = adopt_database(url, *evidence, _json(args.verification), owner=owner)
        print(json.dumps(result, sort_keys=True, indent=2))
        return 0
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        print("database adoption blocked: " + str(exc), file=sys.stderr)
        return 1
    except Exception:
        # Driver diagnostics may include connection parameters or business data.
        print("database adoption blocked: database inspection/transaction failed; no successful adoption",
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
