"""Explicit, reflected legacy identity adoption; never imports another app's ORM.

Inspect first, reconcile the two opaque fingerprints into the manifest, then
copy (dry-run by default) or verify. No source URL is inferred from settings.
"""
from __future__ import annotations

import argparse
import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import stat
import sys

from email_validator import EmailNotValidError, validate_email
from passlib.hash import bcrypt
from sqlalchemy import MetaData, Table, insert, select, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, create_async_engine

from MAPstore.identity.models import Base


class IdentityMigrationError(ValueError):
    """Safe-to-print reconciliation failure; never contains row/credential values."""


_TABLES = ("tenants", "users", "tenant_members", "oauth_identities")
_KINDS = {"merchant", "self_operated"}
_MANIFEST_KEYS = {"version", "tenant_ids", "seller_tenant_ids", "tenant_kinds",
                  "commerce_admin_user_ids", "reconciliation"}
_REQUIRED_COLUMNS = {
    "tenants": {"id", "name", "slug", "commerce_kind", "plan", "created_at"},
    "users": {"id", "email", "phone", "password_hash", "display_name",
              "disabled_at", "created_at"},
    "tenant_members": {"id", "tenant_id", "user_id", "role"},
    "oauth_identities": {"id", "provider", "provider_user_id", "user_id", "email", "created_at"},
}
_UNIQUE_FIELDS = {
    "tenants": [("slug",)], "users": [("email",), ("phone",)],
    "tenant_members": [("tenant_id", "user_id")],
    "oauth_identities": [("provider", "provider_user_id"), ("provider", "user_id")],
}


def _string(value, *, field: str, maximum: int) -> str:
    if (not isinstance(value, str) or not value or value != value.strip()
            or len(value) > maximum or any(ord(c) < 32 for c in value)):
        raise IdentityMigrationError(f"invalid {field}")
    return value


def _ids(manifest: dict, key: str) -> list[str]:
    values = manifest.get(key)
    if not isinstance(values, list):
        raise IdentityMigrationError(f"manifest {key} must be an explicit list")
    for value in values:
        _string(value, field=f"manifest {key}", maximum=36)
    if len(values) != len(set(values)):
        raise IdentityMigrationError(f"duplicate manifest {key}")
    return sorted(values)


def _manifest(value: object) -> dict:
    if (not isinstance(value, dict) or set(value) - _MANIFEST_KEYS
            or type(value.get("version")) is not int or value["version"] != 1):
        raise IdentityMigrationError("invalid manifest version or fields")
    tenants = _ids(value, "tenant_ids")
    sellers = _ids(value, "seller_tenant_ids")
    admins = _ids(value, "commerce_admin_user_ids")
    if not tenants:
        raise IdentityMigrationError("manifest tenant scope is empty")
    if not set(sellers) <= set(tenants):
        raise IdentityMigrationError("seller tenants must be in the selected Commerce scope")
    kinds = value.get("tenant_kinds")
    if not isinstance(kinds, dict) or set(kinds) != set(tenants):
        raise IdentityMigrationError("manifest tenant kinds must cover exactly the selected tenants")
    if any(kind not in _KINDS for kind in kinds.values()):
        raise IdentityMigrationError("ambiguous manifest tenant kind")
    if any(kinds[tenant] != "merchant" for tenant in sellers):
        raise IdentityMigrationError("seller tenants must be merchant tenants")
    return dict(version=1, tenant_ids=tenants, seller_tenant_ids=sellers,
                commerce_admin_user_ids=admins, tenant_kinds=dict(sorted(kinds.items())))


def _date(value, field: str, *, optional: bool = False):
    if value is None and optional:
        return None
    if not isinstance(value, datetime):
        raise IdentityMigrationError(f"invalid {field} timestamp")
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _email(value, *, optional: bool = True):
    if value is None and optional:
        return None
    if value == "" and optional:
        return None
    if not isinstance(value, str) or len(value) > 255:
        raise IdentityMigrationError("invalid identity email")
    try:
        return validate_email(value, check_deliverability=False).normalized.lower()
    except EmailNotValidError:
        raise IdentityMigrationError("invalid identity email") from None


def _password(value):
    if value is None:
        return None
    if not isinstance(value, str) or not re.fullmatch(r"\$2[aby]\$\d{2}\$[./A-Za-z0-9]{53}", value):
        raise IdentityMigrationError("invalid password encoding; reconcile credentials before copy")
    try:
        parsed = bcrypt.from_string(value)
        if not 4 <= parsed.rounds <= 31 or parsed.to_string() != value:
            raise ValueError
    except (ValueError, TypeError):
        raise IdentityMigrationError("invalid password encoding; reconcile credentials before copy") from None
    return value


def _canonical(value):
    if isinstance(value, datetime):
        return _date(value, "identity").isoformat()
    if isinstance(value, dict):
        return {key: _canonical(item) for key, item in sorted(value.items())}
    if isinstance(value, list):
        return [_canonical(item) for item in value]
    return value


def _fingerprint(value) -> str:
    # Only opaque aggregate digests leave the process. No credential values or
    # per-credential digests occur in receipts or error messages.
    encoded = json.dumps(_canonical(value), sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@asynccontextmanager
async def _read_only(engine: AsyncEngine):
    async with engine.connect() as db:
        previous = None
        if db.dialect.name == "sqlite":
            previous = await db.scalar(text("PRAGMA query_only"))
            await db.exec_driver_sql("PRAGMA query_only=ON")
            await db.exec_driver_sql("BEGIN")
        elif db.dialect.name == "postgresql":
            await db.execution_options(isolation_level="REPEATABLE READ")
            await db.begin()
            await db.exec_driver_sql("SET TRANSACTION READ ONLY")
        else:
            raise IdentityMigrationError("source and target must use SQLite or PostgreSQL")
        try:
            yield db
        finally:
            await db.rollback()
            if previous is not None:
                await db.exec_driver_sql("PRAGMA query_only=ON" if previous else "PRAGMA query_only=OFF")
                await db.rollback()


async def _reflect(db: AsyncConnection, name: str, *, optional: bool = False):
    def reflect(connection):
        from sqlalchemy import inspect
        if not inspect(connection).has_table(name):
            if optional:
                return None
            raise IdentityMigrationError(f"source table {name} is missing")
        # resolve_fks=False avoids reflecting the rest of the source application.
        return Table(name, MetaData(), autoload_with=connection, resolve_fks=False)
    table = await db.run_sync(reflect)
    if table is not None and not _REQUIRED_COLUMNS.get(name, set()) <= set(table.c.keys()):
        raise IdentityMigrationError(f"source table {name} has missing identity columns")
    return table


async def _rows(db: AsyncConnection, table: Table, condition=None, *, columns=None) -> list[dict]:
    query = select(*(table.c[name] for name in sorted(columns))) if columns else select(table)
    if condition is not None:
        query = query.where(condition)
    return [dict(row) for row in (await db.execute(query)).mappings()]


def _validate_unique(name: str, rows: list[dict], *, target: bool = False):
    for fields in [("id",), *_UNIQUE_FIELDS[name]]:
        seen = set()
        for row in rows:
            key = tuple(row[field].lower() if field == "email" and row[field]
                        else row[field] for field in fields)
            if any(value is None for value in key):
                continue
            if key in seen:
                label = "target conflict" if target else "ambiguous source"
                raise IdentityMigrationError(f"{label} in {name} identity uniqueness")
            seen.add(key)


async def _source_snapshot(db: AsyncConnection, manifest: dict) -> dict[str, list[dict]]:
    tables = {name: await _reflect(db, name, optional=name == "oauth_identities") for name in _TABLES}
    selected = manifest["tenant_ids"]
    tenants = await _rows(db, tables["tenants"], tables["tenants"].c.id.in_(selected),
                          columns=_REQUIRED_COLUMNS["tenants"])
    if {row["id"] for row in tenants} != set(selected):
        raise IdentityMigrationError("selected source tenant is missing")
    shops = await _reflect(db, "seller_shops", optional=True)
    if shops is not None:
        if "tenant_id" not in shops.c:
            raise IdentityMigrationError("source seller tenant column is missing")
        seller_rows = await _rows(db, shops, shops.c.tenant_id.in_(selected), columns={"tenant_id"})
        seller_ids = [row["tenant_id"] for row in seller_rows]
        if len(seller_ids) != len(set(seller_ids)):
            raise IdentityMigrationError("ambiguous source seller tenants")
        if set(seller_ids) != set(manifest["seller_tenant_ids"]):
            raise IdentityMigrationError("source seller tenants differ from manifest")
    members = await _rows(db, tables["tenant_members"], tables["tenant_members"].c.tenant_id.in_(selected),
                          columns=_REQUIRED_COLUMNS["tenant_members"])
    user_ids = {row["user_id"] for row in members}
    users = await _rows(db, tables["users"], tables["users"].c.id.in_(user_ids),
                        columns=_REQUIRED_COLUMNS["users"])
    if {row["id"] for row in users} != user_ids:
        raise IdentityMigrationError("orphan source Commerce membership")
    if not set(manifest["commerce_admin_user_ids"]) <= user_ids:
        raise IdentityMigrationError("Commerce admin allowlist must reference selected member users")
    oauth = await _rows(db, tables["oauth_identities"], tables["oauth_identities"].c.user_id.in_(user_ids),
                        columns=_REQUIRED_COLUMNS["oauth_identities"]) if tables["oauth_identities"] is not None else []
    result = {name: [] for name in _TABLES}
    for row in tenants:
        kind = row["commerce_kind"]
        if kind not in _KINDS:
            raise IdentityMigrationError("ambiguous source Commerce tenant kind")
        if kind != manifest["tenant_kinds"][row["id"]]:
            raise IdentityMigrationError("source tenant kind differs from manifest")
        result["tenants"].append(dict(
            id=_string(row["id"], field="tenant ID", maximum=36),
            name=_string(row["name"], field="tenant name", maximum=128),
            slug=_string(row["slug"], field="tenant slug", maximum=64),
            commerce_kind=kind, plan=_string(row["plan"], field="tenant plan", maximum=32),
            settings={}, created_at=_date(row["created_at"], "tenant creation")))
    for row in users:
        phone = row["phone"]
        if phone is not None and (not isinstance(phone, str) or not re.fullmatch(r"\+?[0-9]{7,15}", phone)):
            raise IdentityMigrationError("invalid identity phone")
        display = row["display_name"]
        if not isinstance(display, str) or len(display) > 128:
            raise IdentityMigrationError("invalid user display name")
        result["users"].append(dict(
            id=_string(row["id"], field="user ID", maximum=36),
            email=_email(row["email"]), phone=phone,
            password_hash=_password(row["password_hash"]), display_name=display,
            is_commerce_admin=row["id"] in manifest["commerce_admin_user_ids"],
            disabled_at=_date(row["disabled_at"], "user disabled", optional=True),
            created_at=_date(row["created_at"], "user creation")))
    for row in members:
        result["tenant_members"].append(dict(
            id=_string(row["id"], field="member ID", maximum=36),
            tenant_id=_string(row["tenant_id"], field="member tenant ID", maximum=36),
            user_id=_string(row["user_id"], field="member user ID", maximum=36),
            role=_string(row["role"], field="member role", maximum=32)))
    for row in oauth:
        provider, subject = row["provider"], row["provider_user_id"]
        if provider not in {"github", "google"}:
            raise IdentityMigrationError("unvalidated OAuth provider")
        if (not isinstance(subject, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", subject)
                or (provider == "github" and not subject.isdigit())):
            raise IdentityMigrationError("invalid OAuth subject metadata")
        result["oauth_identities"].append(dict(
            id=_string(row["id"], field="OAuth ID", maximum=36), provider=provider,
            provider_user_id=subject, user_id=row["user_id"], email=_email(row["email"]) or "",
            created_at=_date(row["created_at"], "OAuth creation")))
    for name, rows in result.items():
        rows.sort(key=lambda row: row["id"])
        _validate_unique(name, rows)
    return result


async def _target_snapshot(db: AsyncConnection) -> dict[str, list[dict]]:
    from sqlalchemy import inspect
    existing = await db.run_sync(lambda connection: set(inspect(connection).get_table_names()))
    if not set(_TABLES) <= existing:
        raise IdentityMigrationError("target schema missing; run Commerce identity Alembic first")
    rows = {name: await _rows(db, Base.metadata.tables[name]) for name in _TABLES}
    tenant_ids = {row["id"] for row in rows["tenants"]}
    user_ids = {row["id"] for row in rows["users"]}
    if (any(row["tenant_id"] not in tenant_ids or row["user_id"] not in user_ids for row in rows["tenant_members"])
            or any(row["user_id"] not in user_ids for row in rows["oauth_identities"])):
        raise IdentityMigrationError("orphan target identity row")
    return rows


def _diff(source: dict, target: dict) -> dict[str, list[dict]]:
    missing = {}
    for name, rows in source.items():
        by_id = {row["id"]: row for row in target[name]}
        missing[name] = []
        for row in rows:
            existing = by_id.get(row["id"])
            if existing is None:
                missing[name].append(row)
            elif _canonical(existing) != _canonical(row):
                raise IdentityMigrationError(f"target conflict in {name}; existing rows are never overwritten")
        _validate_unique(name, target[name] + missing[name], target=True)
    return missing


def _require_distinct(source: AsyncEngine, target: AsyncEngine):
    """Fast object check only; URLs cannot establish physical DB identity."""
    if source is target:
        raise IdentityMigrationError("source and target must be distinct identity databases")


async def _physical_database_identity(db: AsyncConnection) -> tuple:
    """Identify the connected DB, never a URL/host/data fingerprint.

    These local comparison values never enter migration receipts. PostgreSQL
    requires permission to read pg_control_system; there is no weaker fallback.
    SQLite must have a stat-able main file (memory/temp DBs are unsupported).
    """
    backend = db.dialect.name
    if backend not in {"sqlite", "postgresql"}:
        raise IdentityMigrationError("unsupported physical database identity backend")
    try:
        if backend == "sqlite":
            files = [row[2] for row in (await db.exec_driver_sql("PRAGMA database_list")).all()
                     if row[1] == "main"]
            if len(files) != 1 or not isinstance(files[0], str) or not files[0]:
                raise IdentityMigrationError("physical database identity unavailable")
            file = Path(files[0]).resolve(strict=True)
            info = file.stat()
            if not stat.S_ISREG(info.st_mode) or info.st_ino <= 0 or info.st_dev < 0:
                raise IdentityMigrationError("physical database identity unavailable")
            # realpath resolves URI/symlink paths; device+inode also catches hardlinks.
            return backend, info.st_dev, info.st_ino
        row = (await db.execute(text(
            "SELECT control.system_identifier::text, database.oid::bigint "
            "FROM pg_catalog.pg_control_system() AS control "
            "CROSS JOIN pg_catalog.pg_database AS database "
            "WHERE database.datname = pg_catalog.current_database()"
        ))).one_or_none()
        if (row is None or not isinstance(row[0], str)
                or not re.fullmatch(r"[1-9][0-9]{0,19}", row[0])
                or int(row[0]) > 2**64 - 1
                or type(row[1]) is not int or not 0 < row[1] <= 2**32 - 1):
            raise IdentityMigrationError("physical database identity unavailable")
        return backend, int(row[0]), row[1]
    except IdentityMigrationError:
        raise
    except (SQLAlchemyError, OSError, ValueError, TypeError, RuntimeError):
        raise IdentityMigrationError("physical database identity unavailable") from None


async def _require_distinct_connections(source: AsyncConnection, target: AsyncConnection):
    a = await _physical_database_identity(source)
    b = await _physical_database_identity(target)
    if a == b:
        raise IdentityMigrationError("source and target must be distinct identity databases")


async def migrate_identity(source: AsyncEngine, target: AsyncEngine, manifest: dict,
                           *, mode: str = "inspect", dry_run: bool = True) -> dict:
    """Inspect/copy/verify selected identities. Only explicit copy may write target."""
    if mode not in {"inspect", "copy", "verify"} or type(dry_run) is not bool:
        raise IdentityMigrationError("invalid migration mode")
    _require_distinct(source, target)
    selection = _manifest(manifest)
    try:
        async with _read_only(source) as db:
            rows = await _source_snapshot(db, selection)
            source_fingerprint = _fingerprint(rows)
            manifest_fingerprint = _fingerprint(selection)
            if mode != "inspect":
                reconciled = manifest.get("reconciliation")
                if not isinstance(reconciled, dict):
                    raise IdentityMigrationError("explicit reconciliation is required before copy/verify")
                if reconciled != dict(source_fingerprint=source_fingerprint, manifest_fingerprint=manifest_fingerprint):
                    raise IdentityMigrationError("stale reconciliation; inspect and reconcile the manifest again")
            receipt = dict(mode=mode, dry_run=mode != "copy" or dry_run,
                           counts={name: len(values) for name, values in rows.items()},
                           inserted_counts=dict.fromkeys(_TABLES, 0),
                           existing_counts=dict.fromkeys(_TABLES, 0),
                           tenant_ids=selection["tenant_ids"],
                           seller_tenant_ids=selection["seller_tenant_ids"],
                           commerce_admin_user_ids=selection["commerce_admin_user_ids"],
                           source_fingerprint=source_fingerprint,
                           manifest_fingerprint=manifest_fingerprint, verified=False)
            apply = mode == "copy" and not dry_run
            async with target.connect() as destination:
                async with destination.begin():
                    await _require_distinct_connections(db, destination)
                    if apply and destination.dialect.name == "sqlite":
                        await destination.exec_driver_sql("BEGIN IMMEDIATE")
                    elif apply and destination.dialect.name == "postgresql":
                        await destination.exec_driver_sql(
                            "LOCK TABLE tenants, users, tenant_members, oauth_identities IN SHARE ROW EXCLUSIVE MODE")
                    target_rows = await _target_snapshot(destination)
                    missing = _diff(rows, target_rows)
                    receipt["existing_counts"] = {name: len(rows[name]) - len(values) for name, values in missing.items()}
                    if mode == "verify" and any(missing.values()):
                        raise IdentityMigrationError("target identity rows missing")
                    if apply:
                        for name in _TABLES:
                            if missing[name]:
                                await destination.execute(insert(Base.metadata.tables[name]), missing[name])
                        if any(_diff(rows, await _target_snapshot(destination)).values()):
                            raise IdentityMigrationError("target verification failed")
                        receipt["inserted_counts"] = {name: len(values) for name, values in missing.items()}
                    receipt["verified"] = mode == "verify" or apply
            return receipt
    except IdentityMigrationError:
        raise
    except (SQLAlchemyError, ValueError, TypeError, OSError):
        raise IdentityMigrationError("identity database operation failed; no partial copy was committed") from None


def _engine(url: str) -> AsyncEngine:
    if not url.startswith(("sqlite+aiosqlite://", "postgresql+asyncpg://")):
        raise IdentityMigrationError("explicit URL must use SQLite aiosqlite or PostgreSQL asyncpg")
    try:
        return create_async_engine(url, echo=False, hide_parameters=True)
    except (SQLAlchemyError, ValueError, ImportError):
        raise IdentityMigrationError("explicit identity database URL is invalid") from None


def _unique_manifest_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise IdentityMigrationError("duplicate manifest key")
        result[key] = value
    return result


async def _run(args) -> dict:
    try:
        manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"),
                              object_pairs_hook=_unique_manifest_object)
    except IdentityMigrationError:
        raise
    except (OSError, ValueError):
        raise IdentityMigrationError("manifest cannot be read as JSON") from None
    source, target = _engine(args.source_url), _engine(args.target_url)
    try:
        return await migrate_identity(source, target, manifest,
                                      mode=args.mode, dry_run=not args.apply)
    finally:
        await source.dispose()
        await target.dispose()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("inspect", "copy", "verify"))
    parser.add_argument("--source-url", required=True)
    parser.add_argument("--target-url", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--apply", action="store_true", help="commit copy into the explicit target")
    args = parser.parse_args(argv)
    if args.apply and args.mode != "copy":
        parser.error("--apply is valid only for copy")
    try:
        print(json.dumps(asyncio.run(_run(args)), sort_keys=True))
    except IdentityMigrationError as exc:
        print(json.dumps({"ok": False, "error": str(exc)}), file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
