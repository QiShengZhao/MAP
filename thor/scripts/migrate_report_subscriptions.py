"""Copy Thor report subscriptions out of the legacy Shop Support database.

The source is never deleted. Run ``copy`` during the pre-cutover write freeze,
deploy Thor code that reads/writes PLATFORM, then run ``revoke-source`` to
verify parity under a source table lock and remove Support runtime grants.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import date, datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from sqlalchemy import inspect, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

from thor.domain.report_models import ReportSubscription


SOURCE_ENV = "THOR_REPORT_SUBSCRIPTIONS_SOURCE_ADMIN_URL"
TARGET_ENV = "THOR_PLATFORM_DATABASE_ADMIN_URL"
_TABLE = ReportSubscription.__table__
_BATCH_SIZE = 500


class MigrationError(RuntimeError):
    """Unsafe source/target state or non-identical rows."""


def _database_identity(value: str) -> tuple[Any, ...]:
    try:
        url = make_url(value)
    except Exception as exc:  # noqa: BLE001
        raise MigrationError("invalid migration database URL") from exc
    backend = url.get_backend_name()
    if backend == "postgresql":
        if not url.host or not url.database:
            raise MigrationError("admin URL must identify a PostgreSQL database")
        return backend, url.host.lower(), url.port or 5432, url.database
    # SQLite is accepted only by the unit-level API, never by the CLI.
    if backend == "sqlite":
        return backend, str(url.database)
    raise MigrationError("migration requires PostgreSQL databases")


def load_urls() -> tuple[str, str]:
    source = os.environ.get(SOURCE_ENV, "").strip()
    target = os.environ.get(TARGET_ENV, "").strip()
    if not source or not target:
        raise MigrationError(f"{SOURCE_ENV} and {TARGET_ENV} are both required")
    source_identity = _database_identity(source)
    target_identity = _database_identity(target)
    if source_identity[0] != "postgresql" or target_identity[0] != "postgresql":
        raise MigrationError("CLI accepts PostgreSQL admin URLs only")
    if source_identity == target_identity:
        raise MigrationError("source and target resolve to the same physical database")
    return source, target


def _canonical(row: Any) -> str:
    values = dict(row)
    for key, value in values.items():
        if isinstance(value, (datetime, date)):
            values[key] = value.isoformat()
    return json.dumps(values, sort_keys=True, separators=(",", ":"), default=str)


async def _service_context(conn) -> None:
    if conn.dialect.name == "postgresql":
        await conn.execute(text("SET LOCAL app.is_service = 'true'"))


async def _table_exists(conn) -> bool:
    return await conn.run_sync(lambda sync: inspect(sync).has_table(_TABLE.name))


async def _batches(conn):
    last_id = None
    while True:
        statement = select(_TABLE).order_by(_TABLE.c.id).limit(_BATCH_SIZE)
        if last_id is not None:
            statement = statement.where(_TABLE.c.id > last_id)
        rows = (await conn.execute(statement)).mappings().all()
        if not rows:
            return
        yield rows
        last_id = rows[-1]["id"]


async def _assert_target_matches_source(source_conn, target_conn, *, copy: bool) -> tuple[int, int]:
    matched = copied = 0
    async for rows in _batches(source_conn):
        ids = [row["id"] for row in rows]
        existing = (await target_conn.execute(
            select(_TABLE).where(_TABLE.c.id.in_(ids)))).mappings().all()
        by_id = {row["id"]: row for row in existing}
        missing = []
        for source_row in rows:
            target_row = by_id.get(source_row["id"])
            if target_row is None:
                missing.append(dict(source_row))
            elif _canonical(target_row) != _canonical(source_row):
                raise MigrationError("divergent rows share a report subscription ID")
            else:
                matched += 1
        if missing and copy:
            await target_conn.execute(_TABLE.insert(), missing)
            copied += len(missing)
            matched += len(missing)
        elif missing:
            raise MigrationError("target is missing report subscriptions from source")
    return matched, copied


async def migrate(source_url: str, target_url: str, *, mode: str) -> dict[str, int | str]:
    """Copy, verify, or revoke legacy runtime access without deleting rows."""
    if mode not in {"copy", "verify", "revoke-source"}:
        raise MigrationError("unsupported migration mode")
    source_identity = _database_identity(source_url)
    target_identity = _database_identity(target_url)
    if source_identity == target_identity:
        raise MigrationError("source and target resolve to the same physical database")

    source_engine = create_async_engine(source_url)
    target_engine = create_async_engine(target_url)
    try:
        async with source_engine.connect() as source_conn:
            if mode == "revoke-source" and source_conn.dialect.name == "postgresql":
                async with source_conn.begin():
                    if not await _table_exists(source_conn):
                        return {"mode": mode, "matched": 0, "copied": 0}
                    await source_conn.execute(text(
                        "LOCK TABLE report_subscriptions IN ACCESS EXCLUSIVE MODE"))
                    if not await _table_exists(source_conn):
                        return {"mode": mode, "matched": 0, "copied": 0}
                    await _service_context(source_conn)
                    async with target_engine.connect() as target_conn:
                        async with target_conn.begin():
                            if not await _table_exists(target_conn):
                                raise MigrationError("Thor PLATFORM report_subscriptions table is missing")
                            await _service_context(target_conn)
                            matched, _ = await _assert_target_matches_source(
                                source_conn, target_conn, copy=False)
                    role_exists = await source_conn.scalar(text(
                        "SELECT EXISTS (SELECT 1 FROM pg_roles WHERE rolname='support_runtime')"))
                    if not role_exists:
                        raise MigrationError("support_runtime role is missing; source access unchanged")
                    await source_conn.execute(text(
                        "REVOKE ALL PRIVILEGES ON TABLE report_subscriptions FROM support_runtime"))
                    still_readable = await source_conn.scalar(text(
                        "SELECT has_table_privilege('support_runtime', "
                        "'report_subscriptions', 'SELECT')"))
                    if still_readable:
                        raise MigrationError(
                            "support_runtime retains inherited SELECT access; source cutover refused")
                    return {"mode": mode, "matched": matched, "copied": 0}

            async with source_conn.begin():
                if not await _table_exists(source_conn):
                    return {"mode": mode, "matched": 0, "copied": 0}
                if mode == "copy" and source_conn.dialect.name == "postgresql":
                    await source_conn.execute(text(
                        "LOCK TABLE report_subscriptions IN SHARE MODE"))
                await _service_context(source_conn)
                async with target_engine.begin() as target_conn:
                    if not await _table_exists(target_conn):
                        raise MigrationError("Thor PLATFORM report_subscriptions table is missing")
                    await _service_context(target_conn)
                    matched, copied = await _assert_target_matches_source(
                        source_conn, target_conn, copy=(mode == "copy"))
                    if mode == "copy":
                        # Re-read while the source table lock is held; catches an
                        # unexpected concurrent writer on dialects without table locks.
                        await _assert_target_matches_source(
                            source_conn, target_conn, copy=False)
        return {"mode": mode, "matched": matched, "copied": copied}
    finally:
        await source_engine.dispose()
        await target_engine.dispose()


async def _main(mode: str) -> int:
    source, target = load_urls()
    result = await migrate(source, target, mode=mode)
    print(json.dumps(result, sort_keys=True))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("copy", "verify", "revoke-source"))
    args = parser.parse_args()
    try:
        return asyncio.run(_main(args.mode))
    except Exception as exc:  # noqa: BLE001
        print(f"report-subscription migration blocked: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
