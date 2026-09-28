"""Explicit, read-only-source SellerShop transfer into Commerce Catalog.

Import Commerce identity first. Inspect and reconcile this separate manifest,
then copy with --apply; no sessions, tokens, or foreign ORM are read/copied.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import re

from sqlalchemy import MetaData, Table, inspect, insert, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import create_async_engine

from MAPstore.backend.domain.seller_models import SellerShop, SellerShopEvent
from MAPstore.identity.migrate import (IdentityMigrationError, _fingerprint, _read_only,
                                       _require_distinct, _require_distinct_connections)


class SellerMigrationError(ValueError):
    """Safe-to-print reconciliation failure without row or credential values."""


_FIELDS = ("id", "tenant_id", "store_name", "store_slug", "store_logo", "names",
           "description", "status", "commission_rate_bps", "contact_email", "created_at", "updated_at")


def _manifest(value: dict) -> dict:
    if (not isinstance(value, dict) or set(value) - {"version", "tenant_kinds", "reconciliation"}
            or type(value.get("version")) is not int or value["version"] != 1):
        raise SellerMigrationError("invalid seller manifest")
    kinds = value.get("tenant_kinds")
    if (not isinstance(kinds, dict) or not kinds
            or any(not isinstance(tid, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,36}", tid)
                   or kind not in {"merchant", "self_operated"} for tid, kind in kinds.items())):
        raise SellerMigrationError("explicit Commerce tenant kinds required")
    return {"version": 1, "tenant_kinds": dict(sorted(kinds.items()))}


async def _table(db, name: str, *, archived: bool = False):
    def reflect(conn):
        inspector = inspect(conn)
        schema = None
        if not inspector.has_table(name):
            if archived and conn.dialect.name == "postgresql" and inspector.has_table(name, schema="legacy_commerce"):
                schema = "legacy_commerce"
            else:
                raise SellerMigrationError("required owner migration table missing")
        return Table(name, MetaData(), schema=schema, autoload_with=conn, resolve_fks=False)
    return await db.run_sync(reflect)


def _validate_rows(rows: list[dict], kinds: dict) -> None:
    for field in ("id", "tenant_id", "store_slug"):
        values = [row[field] for row in rows]
        if len(values) != len(set(values)) or any(not value for value in values):
            raise SellerMigrationError("ambiguous seller uniqueness")
    for row in rows:
        if (row["status"] not in {"apply", "approved", "active", "rejected", "suspended"}
                or type(row["commission_rate_bps"]) is not int
                or not 0 <= row["commission_rate_bps"] <= 10000
                or (kinds[row["tenant_id"]] == "self_operated" and row["commission_rate_bps"])):
            raise SellerMigrationError("invalid historical seller state or money fields")
        if not isinstance(row["names"], dict):
            raise SellerMigrationError("invalid historical seller translations")
        for key, maximum in {"id":36, "tenant_id":36, "store_name":128, "store_slug":64,
                             "store_logo":512, "contact_email":255}.items():
            if not isinstance(row[key], str) or len(row[key]) > maximum:
                raise SellerMigrationError("invalid historical seller string")
        if not row["created_at"] or not row["updated_at"]:
            raise SellerMigrationError("historical seller timestamps required")


async def migrate_shops(source, target, identity, manifest: dict, *,
                         mode: str = "inspect", dry_run: bool = True) -> dict:
    if mode not in {"inspect", "copy", "verify"} or type(dry_run) is not bool:
        raise SellerMigrationError("invalid seller migration mode")
    try:
        _require_distinct(source, target)
        _require_distinct(identity, target)
        normalized = _manifest(manifest)
        kinds = normalized["tenant_kinds"]
        async with target.begin() as destination:
            # Keep both read-only snapshots and the checked destination connection
            # through verification. Source cleanup must succeed before target commit.
            async with _read_only(identity) as identity_db, _read_only(source) as origin:
                await _require_distinct_connections(origin, destination)
                await _require_distinct_connections(identity_db, destination)
                tenants = await _table(identity_db, "tenants")
                if "commerce_kind" not in tenants.c:
                    raise SellerMigrationError("Commerce identity schema incomplete")
                found = dict((await identity_db.execute(select(tenants.c.id, tenants.c.commerce_kind)
                             .where(tenants.c.id.in_(kinds)))).all())
                if found != kinds:
                    raise SellerMigrationError("Commerce identity tenant reconciliation failed")
                shops = await _table(origin, "seller_shops", archived=True)
                if not set(_FIELDS) <= set(shops.c.keys()):
                    raise SellerMigrationError("historical seller schema incomplete")
                rows = [dict(row) for row in (await origin.execute(select(*[shops.c[key] for key in _FIELDS])
                        .where(shops.c.tenant_id.in_(kinds)).order_by(shops.c.id))).mappings()]
                _validate_rows(rows, kinds)
                source_fingerprint, manifest_fingerprint = _fingerprint(rows), _fingerprint(normalized)
                if mode != "inspect" and manifest.get("reconciliation") != {
                        "source_fingerprint": source_fingerprint, "manifest_fingerprint": manifest_fingerprint}:
                    raise SellerMigrationError("missing or stale seller reconciliation")
                expected = [{**row, "commerce_kind": kinds[row["tenant_id"]], "version": 1} for row in rows]
                apply = mode == "copy" and not dry_run
                if apply and destination.dialect.name == "postgresql":
                    await destination.exec_driver_sql("LOCK TABLE seller_shops IN SHARE ROW EXCLUSIVE MODE")
                current = [dict(row) for row in (await destination.execute(select(SellerShop.__table__))).mappings()]
                by_id = {row["id"]: row for row in current}
                missing = []
                for row in expected:
                    old = by_id.get(row["id"])
                    if old is not None:
                        if _fingerprint(old) != _fingerprint(row):
                            raise SellerMigrationError("target seller conflict")
                    elif any(item["tenant_id"] == row["tenant_id"] or item["store_slug"] == row["store_slug"] for item in current):
                        raise SellerMigrationError("target seller uniqueness conflict")
                    else:
                        missing.append(row)
                if mode == "verify" and missing:
                    raise SellerMigrationError("target seller rows missing")
                if apply and missing:
                    await destination.execute(insert(SellerShop), missing)
                    await destination.execute(insert(SellerShopEvent), [{
                        "tenant_id": row["tenant_id"], "shop_id": row["id"],
                        "actor_id": "commerce:migration", "actor_kind": "service",
                        "action": "shop.migrated", "before": {},
                        "after": {"source_fingerprint": source_fingerprint, "status":row["status"]},
                        "request_id": "migration:" + manifest_fingerprint[:64]} for row in missing])
                    actual = [dict(row) for row in (await destination.execute(select(SellerShop.__table__)
                              .where(SellerShop.id.in_([row["id"] for row in expected])))).mappings()]
                    if _fingerprint(sorted(actual, key=lambda row: row["id"])) != _fingerprint(expected):
                        raise SellerMigrationError("target seller verification failed")
            return {"mode": mode, "dry_run": not apply, "count":len(rows),
                    "inserted":len(missing) if apply else 0, "verified": apply or mode == "verify",
                    "source_fingerprint":source_fingerprint, "manifest_fingerprint":manifest_fingerprint}
    except SellerMigrationError:
        raise
    except IdentityMigrationError as exc:
        raise SellerMigrationError(str(exc)) from None
    except (SQLAlchemyError, ValueError, TypeError, OSError):
        raise SellerMigrationError("seller migration database operation failed; no partial copy committed") from None


def _unique_manifest_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise SellerMigrationError("duplicate seller manifest key")
        result[key] = value
    return result


async def _run(args):
    try:
        manifest = json.loads(Path(args.manifest).read_text(encoding="utf-8"),
                              object_pairs_hook=_unique_manifest_object)
    except SellerMigrationError:
        raise
    except (OSError, ValueError):
        raise SellerMigrationError("seller manifest cannot be read as JSON") from None
    engines = [create_async_engine(url, echo=False, hide_parameters=True)
               for url in (args.source_url, args.catalog_url, args.identity_url)]
    try:
        return await migrate_shops(*engines, manifest, mode=args.mode, dry_run=not args.apply)
    finally:
        for engine in engines:
            await engine.dispose()


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("inspect", "copy", "verify"))
    for name in ("source", "catalog", "identity"):
        parser.add_argument(f"--{name}-url", required=True)
    parser.add_argument("--manifest", required=True)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args(argv)
    if args.apply and args.mode != "copy":
        parser.error("--apply is valid only for copy")
    try:
        print(json.dumps(asyncio.run(_run(args)), sort_keys=True))
        return 0
    except (SellerMigrationError, ValueError, OSError):
        print(json.dumps({"ok":False, "error":"seller migration blocked; reconcile manifest and owner schemas"}))
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
