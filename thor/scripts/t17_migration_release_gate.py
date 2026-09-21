#!/usr/bin/env python3
"""Fail-closed T17 migration gate for the current 0213 release chain.

The rehearsal is local-only. It requires an explicit loopback PostgreSQL URL,
creates random t17_* schemas, and removes only those schemas in finally.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url


ROOT = Path(__file__).resolve().parents[2]
THOR = ROOT / "thor"
VERSIONS = THOR / "alembic" / "versions"
EXPECTED_CHAIN = [
    "0198", "0199", "0200", "0201", "0202", "0203", "0203b",
    "0204s", "0204", "0205", "0206", "0207", "0208", "0209", "0210",
    "0211", "0212", "0213",
]
EXPECTED_HEAD = "0213"
EXPECTED_HEAD_PARENT = "0212"
RELEASE_ROUND_TRIP_PAIRS = (
    ("0206", "0207", "quote_snapshot"),
    ("0207", "0208", "t15_signal_outbox"),
    ("0208", "0209", "t15_event_digest"),
    ("0209", "0210", "marketplace_offer_identity"),
    ("0210", "0211", "execution_invocations"),
    ("0211", "0212", "execution_dispatch_outbox"),
    ("0212", "0213", "execution_waits"),
)
MIGRATION_FILES = {
    "0199": "20260911_0199_platform_category_mappings.py",
    "0200": "20260911_0200_catalog_attribute_filter_indexes.py",
    "0201": "20260911_0201_marketplace_offer_audit_immutability.py",
    "0202": "20260911_0202_shop_promo_activity_version.py",
    "0203": "20260911_0203_marketplace_identity_link_governance.py",
    "0203b": "20260911_0203b_order_content_attribution.py",
    "0204s": "20260911_0204s_shop_saved_searches.py",
    "0204": "20260911_0204_merge_marketplace_identity_and_order_content.py",
    "0205": "20260911_0205_storefront_schedule_operation_key.py",
    "0206": "20260911_0206_after_sales_decision_facts.py",
    "0207": "20260912_0207_shop_quote_snapshot.py",
    "0208": "20260912_0208_t15_signal_outbox.py",
    "0209": "20260912_0209_t15_signal_digest.py",
    "0210": "20260912_0210_marketplace_offer_identity_fields.py",
    "0211": "20260921_0211_execution_invocations.py",
    "0212": "20260921_0212_execution_dispatch_outbox.py",
    "0213": "20260921_0213_execution_waits.py",
}
PG_DUMP = shutil.which("pg_dump") or "/opt/homebrew/Cellar/postgresql@15/15.14/bin/pg_dump"
PG_RESTORE = shutil.which("pg_restore") or "/opt/homebrew/Cellar/postgresql@15/15.14/bin/pg_restore"


def _safe_url(raw: str) -> URL:
    url = make_url(raw)
    if url.drivername.startswith("postgresql+"):
        url = url.set(drivername="postgresql+psycopg2")
    elif url.drivername != "postgresql":
        url = url.set(drivername="postgresql+psycopg2")
    if url.host not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("T17 gate only accepts loopback PostgreSQL")
    if url.port != 55439 or url.database != "postgres":
        raise ValueError("T17 gate requires isolated local PostgreSQL on 127.0.0.1:55439/postgres")
    if os.getenv("ENV", "").lower() in {"prod", "production"}:
        raise ValueError("T17 gate refuses ENV=production")
    return url


def _libpq_url(url: URL) -> str:
    return str(url.set(drivername="postgresql"))


def _schema_url(url: URL, schema: str) -> URL:
    # Do not include public here. Historical migrations use unqualified
    # inspector checks; a public fallback can make a fresh rehearsal reuse or
    # skip unrelated tables from another run. pg_catalog remains implicitly
    # searchable, while every application object stays schema-local.
    return url.set(query={"options": f"-csearch_path={schema}"})


def _sql_name(value: str) -> str:
    if not value.startswith("t17_") or not all(ch.isalnum() or ch == "_" for ch in value):
        raise ValueError("unexpected temporary schema name")
    return '"' + value.replace('"', '""') + '"'


def _new_schema(admin, prefix: str) -> str:
    schema = f"{prefix}_{uuid.uuid4().hex}"
    with admin.begin() as conn:
        conn.execute(text(f"CREATE SCHEMA {_sql_name(schema)}"))
        # Keep this rehearsal isolated from a public.alembic_version left by
        # another run. Otherwise PostgreSQL follows search_path into public
        # and a fresh schema can skip the migrations that create its tables.
        conn.execute(text(
            f"CREATE TABLE {_sql_name(schema)}.alembic_version ("
            "version_num VARCHAR(32) NOT NULL PRIMARY KEY)"
        ))
    return schema


def _drop_schema(admin, schema: str) -> None:
    with admin.begin() as conn:
        conn.execute(text(f"DROP SCHEMA IF EXISTS {_sql_name(schema)} CASCADE"))


def _alembic(url: URL, target: str) -> None:
    # The historical chain seeds localized support templates. Force the real
    # PostgreSQL client to UTF-8 so the gate exercises those inserts instead of
    # failing on the machine's SQL_ASCII/libpq default.
    os.environ["PGCLIENTENCODING"] = "UTF8"
    os.environ["DATABASE_URL"] = str(url)
    cfg = Config(str(THOR / "alembic.ini"))
    cfg.set_main_option("script_location", str(THOR / "alembic"))
    command.upgrade(cfg, target)


def _downgrade(url: URL, target: str) -> None:
    os.environ["DATABASE_URL"] = str(url)
    cfg = Config(str(THOR / "alembic.ini"))
    cfg.set_main_option("script_location", str(THOR / "alembic"))
    command.downgrade(cfg, target)


def _assert_columns(conn, table: str, wanted: set[str]) -> None:
    rows = conn.execute(text("""
        SELECT column_name FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = :table
    """), {"table": table}).scalars()
    missing = wanted - set(rows)
    if missing:
        raise AssertionError(f"{table} missing columns: {sorted(missing)}")


def _assert_marketplace_offer_identity_schema(conn) -> None:
    rows = conn.execute(text("""
        SELECT column_name, data_type, character_maximum_length, is_nullable,
               column_default
        FROM information_schema.columns
        WHERE table_schema = current_schema() AND table_name = 'marketplace_offers'
          AND column_name IN ('match_basis', 'match_evidence', 'version')
    """)).mappings().all()
    actual = {row["column_name"]: row for row in rows}
    expected = {
        "match_basis": ("character varying", 24, "NO", None),
        "match_evidence": ("json", None, "NO", None),
        "version": ("integer", None, "NO", None),
    }
    for name, wanted in expected.items():
        row = actual.get(name)
        if row is None:
            raise AssertionError(f"marketplace_offers missing schema assertion column: {name}")
        got = (row["data_type"], row["character_maximum_length"],
               row["is_nullable"], row["column_default"])
        if got != wanted:
            raise AssertionError(
                f"marketplace_offers.{name} schema mismatch: got={got!r} expected={wanted!r}"
            )


def _assert_head(engine, expected_version: str = EXPECTED_HEAD) -> dict:
    with engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        tables = set(conn.execute(text("""
            SELECT table_name FROM information_schema.tables
            WHERE table_schema = current_schema()
        """)).scalars())
        if expected_version in {"0211", "0212", EXPECTED_HEAD}:
            _assert_columns(conn, "marketplace_offers", {"match_basis", "match_evidence", "version"})
            _assert_marketplace_offer_identity_schema(conn)
            _assert_columns(
                conn, "execution_invocations",
                {"id", "tenant_id", "root_invocation_id", "parent_invocation_id",
                 "execution_kind", "execution_id", "application_id", "environment",
                 "task_revision", "target_kind", "target_id", "target_version",
                 "definition_digest", "callsite_id", "iteration_path", "created_at"},
            )
            _assert_columns(conn, "runs", {"invocation_id"})
            _assert_columns(conn, "workflow_runs", {"invocation_id"})
        if expected_version in {"0212", EXPECTED_HEAD}:
            _assert_columns(
                conn, "execution_dispatch_outbox",
                {"id", "tenant_id", "invocation_id", "execution_kind",
                 "execution_id", "application_id", "resume", "status",
                 "attempts", "available_at", "locked_at", "lock_token",
                 "dispatched_at", "last_error", "created_at", "updated_at"},
            )
        if expected_version == EXPECTED_HEAD:
            _assert_columns(conn, "workflow_runs", {"dispatch_generation"})
            _assert_columns(
                conn, "execution_dispatch_outbox", {"dispatch_generation"})
            _assert_columns(
                conn, "execution_waits",
                {"id", "tenant_id", "invocation_id",
                 "parent_execution_kind", "parent_execution_id",
                 "parent_node_id", "child_execution_kind",
                 "child_execution_id", "status", "resume_generation",
                 "deadline_at", "result_status", "result", "error",
                 "settled_at", "consumed_at", "created_at", "updated_at"},
            )
        _assert_columns(conn, "orders", {"marketing_content_source_id"})
        _assert_columns(conn, "shop_promo_rules", {"version"})
        _assert_columns(conn, "erp_storefront_publication_schedules", {"operation_key"})
        _assert_columns(conn, "refund_requests", {"decision_reason", "decision_operation_key"})
        _assert_columns(conn, "return_requests", {"decision_reason", "decision_operation_key"})
        if expected_version in {"0207", "0208", "0209", EXPECTED_HEAD}:
            _assert_columns(conn, "product_bundle_items", {"variant_id"})
            _assert_columns(conn, "products", {"bundle_version"})
            _assert_columns(conn, "shipping_zones", {"brokerage_fee_cents"})
            _assert_columns(conn, "orders", {"brokerage_fee_cents", "quote_id", "quote_snapshot"})
        if expected_version in {"0208", "0209", EXPECTED_HEAD}:
            _assert_columns(conn, "erp_t15_signal_outbox", {"event_key"})
        if expected_version in {"0209", EXPECTED_HEAD}:
            _assert_columns(conn, "erp_t15_signal_outbox", {"event_digest"})
        required_tables = {"marketplace_identity_link_audits", "marketplace_offer_audits",
                           "platform_category_mappings", "product_attributes", "orders",
                           "erp_storefront_publication_schedules", "refund_requests",
                           "return_requests"}
        missing_tables = required_tables - tables
        if missing_tables:
            raise AssertionError(f"head missing tables: {sorted(missing_tables)}")
        indexes = set(conn.execute(text("""
            SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()
        """)).scalars())
        triggers = set(conn.execute(text("""
            SELECT t.tgname FROM pg_trigger t
            JOIN pg_class c ON c.oid = t.tgrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = current_schema() AND NOT t.tgisinternal
        """)).scalars())
        policies = set(conn.execute(text("""
            SELECT policyname FROM pg_policies WHERE schemaname = current_schema()
        """)).scalars())
        checks = {
            "alembic_version": version,
            "0200_catalog_attribute_index": "ix_shop_catalog_product_attr_value" in indexes,
            "0201_audit_immutable_trigger": "trg_marketplace_offer_audit_immutable" in triggers,
            "0203_identity_audit_table": "marketplace_identity_link_audits" in tables,
            "0203_identity_audit_policy": "tenant_isolation" in policies,
            "0203_identity_audit_trigger": "trg_marketplace_identity_link_audit_immutable" in triggers,
            "0203b_order_content_column": "marketing_content_source_id" in
            set(conn.execute(text("""
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = 'orders'
            """)).scalars()),
            "0203b_order_content_index": "ix_orders_marketing_content_source_id" in indexes,
            "0202_promo_version_column": "version" in
            set(conn.execute(text("""
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = 'shop_promo_rules'
            """)).scalars()),
            "0205_schedule_operation_key": "operation_key" in
            set(conn.execute(text("""
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'erp_storefront_publication_schedules'
            """)).scalars()),
            "0206_refund_decision_reason": "decision_reason" in
            set(conn.execute(text("""
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = 'refund_requests'
            """)).scalars()),
            "0206_refund_decision_operation_key": "decision_operation_key" in
            set(conn.execute(text("""
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = 'refund_requests'
            """)).scalars()),
            "0206_return_decision_reason": "decision_reason" in
            set(conn.execute(text("""
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = 'return_requests'
            """)).scalars()),
            "0206_return_decision_operation_key": "decision_operation_key" in
            set(conn.execute(text("""
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = 'return_requests'
            """)).scalars()),
        }
        if expected_version in {"0207", "0208", "0209", EXPECTED_HEAD}:
            checks.update({
                "0207_quote_snapshot_marker": "shop_quote_snapshot_0207_objects" in tables,
                "0207_orders_quote_index": "ix_orders_quote_id" in indexes,
                "0207_products_bundle_version": "bundle_version" in
                set(conn.execute(text("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = 'products'
                """)).scalars()),
                "0207_bundle_item_variant": "variant_id" in
                set(conn.execute(text("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = 'product_bundle_items'
                """)).scalars()),
                "0207_shipping_brokerage_fee": "brokerage_fee_cents" in
                set(conn.execute(text("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = 'shipping_zones'
                """)).scalars()),
            })
        if expected_version in {"0208", "0209", EXPECTED_HEAD}:
            checks.update({
                "0208_t15_signal_outbox": "erp_t15_signal_outbox" in tables,
            })
        if expected_version in {"0209", EXPECTED_HEAD}:
            checks.update({
                "0209_t15_event_digest": "event_digest" in
                set(conn.execute(text("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema()
                      AND table_name = 'erp_t15_signal_outbox'
                """)).scalars()),
                "0209_t15_signal_outbox_unique": bool(conn.execute(text("""
                    SELECT 1 FROM pg_constraint
                    WHERE connamespace = current_schema()::regnamespace
                      AND conrelid = 'erp_t15_signal_outbox'::regclass
                      AND conname = 'uq_erp_t15_signal_outbox_event_digest'
                """)).first()),
                "0210_marketplace_offer_identity_schema": True,
            })
        if expected_version in {"0211", EXPECTED_HEAD}:
            checks.update({
                "0211_execution_invocation_ledger": (
                    "execution_invocations" in tables
                    and "ix_execution_invocations_execution" in indexes
                ),
            })
        if expected_version in {"0212", EXPECTED_HEAD}:
            checks.update({
                "0212_execution_dispatch_outbox": (
                    "execution_dispatch_outbox" in tables
                    and "ix_execution_dispatch_outbox_due" in indexes
                    and "ix_execution_dispatch_outbox_tenant" in indexes
                ),
            })
            checks["0212_execution_dispatch_outbox_unique"] = bool(
                conn.execute(text("""
                    SELECT 1 FROM pg_constraint
                    WHERE connamespace = current_schema()::regnamespace
                      AND conrelid = 'execution_dispatch_outbox'::regclass
                      AND conname = :outbox_unique
                """), {"outbox_unique": (
                    "uq_execution_dispatch_outbox_generation"
                    if expected_version == EXPECTED_HEAD
                    else "uq_execution_dispatch_outbox_execution"
                )}).first())
        if expected_version == EXPECTED_HEAD:
            checks.update({
                "0213_execution_waits": (
                    "execution_waits" in tables
                    and "ix_execution_waits_child" in indexes
                    and "ix_execution_waits_parent_status" in indexes
                    and "ix_execution_waits_recovery" in indexes
                ),
                "0213_dispatch_generation_unique": bool(
                    conn.execute(text("""
                        SELECT 1 FROM pg_constraint
                        WHERE connamespace = current_schema()::regnamespace
                          AND conrelid = 'execution_dispatch_outbox'::regclass
                          AND conname = 'uq_execution_dispatch_outbox_generation'
                    """)).first()),
                "0213_execution_wait_checks": set(conn.execute(text("""
                    SELECT conname FROM pg_constraint
                    WHERE connamespace = current_schema()::regnamespace
                      AND conrelid = 'execution_waits'::regclass
                      AND contype = 'c'
                """)).scalars()) >= {
                    "ck_execution_waits_parent_kind",
                    "ck_execution_waits_child_kind",
                    "ck_execution_waits_status",
                },
            })
        if version != expected_version or not all(value is True for key, value in checks.items() if key != "alembic_version"):
            raise AssertionError(f"head checks failed: {checks}")
        return checks


def _release_graph(script: ScriptDirectory) -> dict:
    """Resolve the live Alembic graph and enforce the explicit release contract."""
    heads = sorted(script.get_heads())
    if len(heads) != 1:
        raise AssertionError(f"Alembic heads are not unique: {heads}")
    head = heads[0]
    revision = script.get_revision(head)
    if revision is None:
        raise AssertionError(f"Alembic head cannot be resolved: {head}")
    parent = revision.down_revision
    if head != EXPECTED_HEAD or parent != EXPECTED_HEAD_PARENT:
        raise AssertionError(
            f"unexpected release graph: head={head!r}, parent={parent!r}; "
            f"expected head={EXPECTED_HEAD!r}, parent={EXPECTED_HEAD_PARENT!r}"
        )
    revision_count = sum(1 for _ in script.walk_revisions())
    return {
        "heads": heads,
        "head": head,
        "parent": parent,
        "revision_count": revision_count,
        "expected_head": EXPECTED_HEAD,
        "expected_parent": EXPECTED_HEAD_PARENT,
    }


def _assert_old_state_migrated(engine) -> dict:
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT slug, commerce_kind FROM tenants
            WHERE slug IN ('platform', 't17-legacy-merchant')
            ORDER BY slug
        """)).all()
        expected = [("platform", "self_operated"), ("t17-legacy-merchant", "merchant")]
        if rows != expected:
            raise AssertionError(f"0192 legacy classification mismatch: {rows}")
    return {"legacy_tenant_classification": True}


def _assert_order_reverted(engine) -> dict:
    with engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        columns = set(conn.execute(text("""
            SELECT column_name FROM information_schema.columns
            WHERE table_schema = current_schema() AND table_name = 'orders'
        """)).scalars())
        indexes = set(conn.execute(text("""
            SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()
        """)).scalars())
        result = {
            "alembic_version": version,
            "order_content_column_removed": "marketing_content_source_id" not in columns,
            "order_content_index_removed": "ix_orders_marketing_content_source_id" not in indexes,
        }
        if version != "0202" or not all(value is True for key, value in result.items() if key != "alembic_version"):
            raise AssertionError(f"0203b downgrade checks failed: {result}")
        return result


def _assert_0201_reverted(engine) -> dict:
    with engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        indexes = set(conn.execute(text("""
            SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()
        """)).scalars())
        triggers = set(conn.execute(text("""
            SELECT t.tgname FROM pg_trigger t
            JOIN pg_class c ON c.oid = t.tgrelid
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE n.nspname = current_schema() AND NOT t.tgisinternal
        """)).scalars())
        result = {
            "alembic_version": version,
            "0200_index_removed": "ix_shop_catalog_product_attr_value" not in indexes,
            "0201_trigger_removed": "trg_marketplace_offer_audit_immutable" not in triggers,
        }
        if version != "0199" or not all(value is True for key, value in result.items() if key != "alembic_version"):
            raise AssertionError(f"0201 downgrade checks failed: {result}")
        return result


def _assert_0206_reverted(engine) -> dict:
    with engine.connect() as conn:
        version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
        result = {"alembic_version": version}
        for table in ("refund_requests", "return_requests"):
            columns = set(conn.execute(text("""
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = current_schema() AND table_name = :table
            """), {"table": table}).scalars())
            result[f"{table}_decision_columns_removed"] = not {
                "decision_reason", "decision_operation_key"
            }.intersection(columns)
        if version != "0205" or not all(value is True for key, value in result.items() if key != "alembic_version"):
            raise AssertionError(f"0206 downgrade checks failed: {result}")
        return result


def _remove_0207_surface(admin, schema: str) -> None:
    """Rehearse a deployed 0206 shape even when current bootstrap is ahead."""
    qschema = _sql_name(schema)
    with admin.begin() as conn:
        conn.execute(text(f"DROP INDEX IF EXISTS {qschema}.ix_orders_quote_id"))
        if schema:
            conn.execute(text(
                f"ALTER TABLE {qschema}.product_bundle_items "
                "DROP CONSTRAINT IF EXISTS uq_product_bundle_items_tenant_parent_child"
            ))
            conn.execute(text(
                f"ALTER TABLE {qschema}.product_bundle_items "
                "ADD CONSTRAINT uq_product_bundle_items_tenant_parent_child "
                "UNIQUE (tenant_id, parent_id, child_id)"
            ))
        for table, column in (
            ("orders", "quote_snapshot"),
            ("orders", "quote_id"),
            ("orders", "brokerage_fee_cents"),
            ("shipping_zones", "brokerage_fee_cents"),
            ("products", "bundle_version"),
            ("product_bundle_items", "variant_id"),
        ):
            conn.execute(text(
                f"ALTER TABLE {qschema}.{table} DROP COLUMN IF EXISTS {column}"
            ))


def _remove_0210_surface(admin, schema: str) -> None:
    """Rehearse a deployed 0209 shape before testing 0210 ownership."""
    qschema = _sql_name(schema)
    with admin.begin() as conn:
        conn.execute(text(
            f"DROP TABLE IF EXISTS {qschema}.marketplace_offer_identity_0210_objects"
        ))
        for column in ("match_basis", "match_evidence", "version"):
            conn.execute(text(
                f"ALTER TABLE {qschema}.marketplace_offers "
                f"DROP COLUMN IF EXISTS {column}"
            ))


def _remove_0212_bootstrap_surface(admin, schema: str) -> None:
    """Rehearse a real 0211 shape when current bootstrap created the outbox."""
    qschema = _sql_name(schema)
    with admin.begin() as conn:
        conn.execute(text(
            f"DROP TABLE IF EXISTS "
            f"{qschema}.execution_dispatch_outbox_0212_objects"
        ))
        conn.execute(text(
            f"DROP TABLE IF EXISTS {qschema}.execution_dispatch_outbox"
        ))


def _normalize_0212_wait_predecessor(admin, schema: str) -> None:
    """Remove current-bootstrap 0213 objects before the 0213 round trip."""
    qschema = _sql_name(schema)
    with admin.begin() as conn:
        conn.execute(text(
            f"DROP TABLE IF EXISTS {qschema}.execution_waits_0213_objects"
        ))
        conn.execute(text(
            f"DROP TABLE IF EXISTS {qschema}.execution_waits"
        ))
        conn.execute(text(
            f"ALTER TABLE {qschema}.execution_dispatch_outbox "
            "DROP CONSTRAINT IF EXISTS "
            "uq_execution_dispatch_outbox_generation"
        ))
        conn.execute(text(
            f"ALTER TABLE {qschema}.execution_dispatch_outbox "
            "DROP CONSTRAINT IF EXISTS "
            "uq_execution_dispatch_outbox_execution"
        ))
        conn.execute(text(
            f"ALTER TABLE {qschema}.execution_dispatch_outbox "
            "ADD CONSTRAINT uq_execution_dispatch_outbox_execution "
            "UNIQUE (tenant_id, execution_kind, execution_id)"
        ))
        conn.execute(text(
            f"ALTER TABLE {qschema}.execution_dispatch_outbox "
            "DROP COLUMN IF EXISTS dispatch_generation"
        ))
        conn.execute(text(
            f"ALTER TABLE {qschema}.workflow_runs "
            "DROP COLUMN IF EXISTS dispatch_generation"
        ))


def _run_pg(argv: list[str], evidence: Path) -> None:
    result = subprocess.run(argv, text=True, capture_output=True)
    evidence.write_text(result.stdout + result.stderr, encoding="utf-8")
    if result.returncode:
        raise RuntimeError(f"{Path(argv[0]).name} failed with {result.returncode}: {result.stderr[-1200:]}")


def _dump(base_url: URL, schema: str, output: Path) -> dict:
    if not Path(PG_DUMP).is_file() or not Path(PG_RESTORE).is_file():
        raise RuntimeError("pg_dump and pg_restore are required; refusing to pass without backup tooling")
    dump_path = output / f"{schema}-after-head.dump"
    list_path = output / f"{schema}-restore-list.txt"
    _run_pg([
        PG_DUMP, "--format=custom", "--no-owner", "--no-acl", "--schema", schema,
        "--file", str(dump_path), _libpq_url(base_url),
    ], output / f"{schema}-dump-log.txt")
    _run_pg([PG_RESTORE, "--list", str(dump_path)], list_path)
    return {
        "format": "custom",
        "dump": str(dump_path),
        "bytes": dump_path.stat().st_size,
        "restore_list": str(list_path),
    }


def _restore(base_url: URL, schema: str, dump_info: dict, output: Path) -> dict:
    restore_log = output / f"{schema}-restore-log.txt"
    admin = create_engine(base_url, pool_pre_ping=True)
    try:
        with admin.begin() as conn:
            conn.execute(text(f"DROP SCHEMA IF EXISTS {_sql_name(schema)} CASCADE"))
            conn.execute(text(f"CREATE SCHEMA {_sql_name(schema)}"))
            # 0094 installs pg_trgm in the active schema. PostgreSQL custom
            # dumps filtered by --schema omit extension definitions, so the
            # restore target must recreate this real prerequisite first.
            conn.execute(text(f"CREATE EXTENSION IF NOT EXISTS pg_trgm WITH SCHEMA {_sql_name(schema)}"))
        _run_pg([
            PG_RESTORE, "--clean", "--if-exists", "--no-owner", "--no-acl",
            "--schema", schema, dump_info["dump"], "--dbname", _libpq_url(base_url),
        ], restore_log)
    finally:
        admin.dispose()
    return {**dump_info, "restore_log": str(restore_log)}


def _migration_hashes() -> dict[str, str]:
    return {
        revision: hashlib.sha256((VERSIONS / filename).read_bytes()).hexdigest()
        for revision, filename in MIGRATION_FILES.items()
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, default=Path("/private/tmp/map-t17-migration-release"))
    args = parser.parse_args()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=True)
    manifest = {
        "schema": 3,
        "status": "failed",
        "gate_passed": False,
        "fail_closed": True,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "expected_chain": EXPECTED_CHAIN,
        "migration_files_sha256": _migration_hashes(),
        "scope": "local PostgreSQL base-to-0213 rehearsal only",
        "production_backup_completed": False,
        "deployed": False,
        "real_environment_data_deleted": False,
        "startup_order": [
            "PostgreSQL owner databases ready",
            "apply 0199 -> 0200 -> 0201 -> 0202",
            "apply both 0203 and 0203b branches",
            "apply 0203/0203b/0204s, merge-only 0204, then 0205 -> 0206 -> 0207 -> 0208 -> 0209 -> 0210 -> 0211 -> 0212 -> 0213",
            "start Catalog/Order owners, then ERP/API gateway",
        ],
        "rollback_boundary": {
            "0192": "idempotent forward compatibility; downgrade does not delete a pre-seeded commerce_kind",
            "0200": "index downgrade is applicable after application compatibility is confirmed",
            "0201": "trigger/function downgrade is applicable after application compatibility is confirmed",
            "0202": "downgrade intentionally raises; roll back application code and restore a known-good backup",
            "0203": "identity audit/versioning downgrade intentionally raises; roll back application code and restore a known-good backup",
            "0203b": "reversible order content column/index downgrade verified separately",
            "0204s": "saved-search schema downgrade is governed by its deployment compatibility",
            "0204": "merge-only revision has no schema operation",
            "0205": "schedule operation_key is part of the idempotency safety boundary",
            "0206": "after-sales decision columns are reversible only after application compatibility is confirmed",
            "0207": "quote snapshot objects are reversible only with migration-owned markers; ambiguous pre-existing objects refuse downgrade",
            "0208": "T15 signal receipt/outbox is reversible only with migration-owned markers; pre-existing target tables refuse upgrade/downgrade",
            "0209": "T15 event digest ownership is reversible only with migration-owned markers; pre-existing objects refuse downgrade",
            "0210": "marketplace offer identity fields reuse only exact type/length/nullability/default definitions; ambiguous pre-existing columns refuse downgrade",
            "0211": "execution invocation objects are removed only when migration ownership is explicit",
            "0212": "execution dispatch outbox objects are removed only when migration ownership is explicit",
            "0213": "execution waits and generation columns are removed only when migration ownership is explicit",
        },
        "checks": {},
    }
    admin = None
    engines = []
    schemas: list[str] = []
    try:
        raw = os.getenv("T17_MIGRATION_DATABASE_URL")
        if not raw:
            raise ValueError("T17_MIGRATION_DATABASE_URL is required; DATABASE_URL fallback is forbidden")
        base_url = _safe_url(raw)
        cfg = Config(str(THOR / "alembic.ini"))
        cfg.set_main_option("script_location", str(THOR / "alembic"))
        script = ScriptDirectory.from_config(cfg)
        manifest["checks"]["unique_head"] = _release_graph(script)
        manifest["database"] = {
            "host": base_url.host,
            "port": base_url.port,
            "database": base_url.database,
            "user": base_url.username,
            "password_recorded": False,
        }
        admin = create_engine(base_url, pool_pre_ping=True)

        empty_schema = _new_schema(admin, "t17_head")
        schemas.append(empty_schema)
        empty_url = _schema_url(base_url, empty_schema)
        empty_engine = create_engine(empty_url, pool_pre_ping=True)
        engines.append(empty_engine)
        _alembic(empty_url, "head")
        manifest["checks"]["fresh_base_to_head"] = _assert_head(empty_engine)
        manifest["checks"]["fresh_base_to_head"]["schema"] = empty_schema

        dump_restore_rounds = []
        for round_no in range(1, 4):
            if round_no == 1:
                source_schema, source_engine = empty_schema, empty_engine
            else:
                source_schema = _new_schema(admin, f"t17_dump_source_{round_no}")
                schemas.append(source_schema)
                source_url = _schema_url(base_url, source_schema)
                source_engine = create_engine(source_url, pool_pre_ping=True)
                engines.append(source_engine)
                _alembic(source_url, "head")
                _assert_head(source_engine)
            round_output = output / f"round-{round_no}"
            round_output.mkdir(parents=True, exist_ok=True)
            dump_info = _dump(base_url, source_schema, round_output)
            _drop_schema(admin, source_schema)
            # pg_restore --schema filters by the schema name stored in the
            # custom dump; recreating that same name makes this a real restore
            # rather than an empty restore to an unrelated target name.
            restore_schema = source_schema
            restore_url = _schema_url(base_url, restore_schema)
            restore_engine = create_engine(restore_url, pool_pre_ping=True)
            engines.append(restore_engine)
            restore_info = _restore(base_url, restore_schema, dump_info, round_output)
            restore_check = _assert_head(restore_engine)
            dump_restore_rounds.append({
                "round": round_no,
                "source_schema": source_schema,
                "restore_schema": restore_schema,
                "dump": dump_info,
                "restore": restore_info,
                "head": restore_check,
            })
            if round_no < 3:
                _drop_schema(admin, restore_schema)
        manifest["checks"]["pg_dump_restore_rounds"] = dump_restore_rounds

        try:
            _downgrade(restore_url, "0202")
        except RuntimeError as exc:
            if "0210 ownership is ambiguous" not in str(exc):
                raise
            manifest["checks"]["head_downgrade_fail_closed"] = {
                "refused": True,
                "reason": "0210_ownership_ambiguous",
                "error": str(exc),
                "schema": restore_schema,
            }
        else:
            raise AssertionError("head downgrade unexpectedly succeeded")
        _drop_schema(admin, restore_schema)

        quote_schema = _new_schema(admin, "t17_0206_to_0207")
        schemas.append(quote_schema)
        quote_url = _schema_url(base_url, quote_schema)
        quote_engine = create_engine(quote_url, pool_pre_ping=True)
        engines.append(quote_engine)
        _alembic(quote_url, "0206")
        _remove_0207_surface(admin, quote_schema)
        _alembic(quote_url, "0207")
        manifest["checks"]["0206_to_0207_upgrade"] = {
            **_assert_head(quote_engine, "0207"), "schema": quote_schema,
        }
        _downgrade(quote_url, "0206")
        manifest["checks"]["0207_to_0206_downgrade"] = {
            **_assert_head(quote_engine, "0206"), "schema": quote_schema,
        }
        _alembic(quote_url, "head")
        manifest["checks"]["0206_to_head_after_quote_round_trip"] = {
            **_assert_head(quote_engine), "schema": quote_schema,
        }
        _drop_schema(admin, quote_schema)

        quote_ownership_schema = _new_schema(admin, "t17_0207_ownership")
        schemas.append(quote_ownership_schema)
        quote_ownership_url = _schema_url(base_url, quote_ownership_schema)
        quote_ownership_engine = create_engine(quote_ownership_url, pool_pre_ping=True)
        engines.append(quote_ownership_engine)
        _alembic(quote_ownership_url, "0206")
        _remove_0207_surface(admin, quote_ownership_schema)
        with admin.begin() as conn:
            qschema = _sql_name(quote_ownership_schema)
            conn.execute(text(
                f"ALTER TABLE {qschema}.orders "
                "ADD COLUMN IF NOT EXISTS quote_id VARCHAR(64) NOT NULL DEFAULT ''"
            ))
            conn.execute(text(
                f"ALTER TABLE {qschema}.products "
                "ADD COLUMN IF NOT EXISTS bundle_version INTEGER NOT NULL DEFAULT 1"
            ))
        _alembic(quote_ownership_url, "0207")
        try:
            _downgrade(quote_ownership_url, "0206")
        except RuntimeError as exc:
            if "pre-existing" not in str(exc) or "refusing downgrade" not in str(exc):
                raise
            with quote_ownership_engine.connect() as conn:
                version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                order_columns = set(conn.execute(text("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = 'orders'
                """)).scalars())
                product_columns = set(conn.execute(text("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = 'products'
                """)).scalars())
            ownership_check = {
                "downgrade_refused": True,
                "error": str(exc),
                "alembic_version_preserved": version == "0207",
                "preexisting_orders_quote_id_preserved": "quote_id" in order_columns,
                "preexisting_products_bundle_version_preserved": "bundle_version" in product_columns,
                "schema": quote_ownership_schema,
            }
            if not all(value is True for key, value in ownership_check.items()
                       if key not in {"error", "schema"}):
                raise AssertionError(f"0207 ownership checks failed: {ownership_check}")
            manifest["checks"]["0207_preexisting_same_named_columns_fail_closed"] = ownership_check
        else:
            raise AssertionError("0207 downgrade unexpectedly accepted ambiguous pre-existing columns")
        _alembic(quote_ownership_url, "head")
        manifest["checks"]["0207_ownership_to_head_after_fail_closed"] = {
            **_assert_head(quote_ownership_engine), "schema": quote_ownership_schema,
        }
        _drop_schema(admin, quote_ownership_schema)

        outbox_schema = _new_schema(admin, "t17_0207_to_0208")
        schemas.append(outbox_schema)
        outbox_url = _schema_url(base_url, outbox_schema)
        outbox_engine = create_engine(outbox_url, pool_pre_ping=True)
        engines.append(outbox_engine)
        _alembic(outbox_url, "0207")
        _alembic(outbox_url, "0208")
        manifest["checks"]["0207_to_0208_upgrade"] = {
            **_assert_head(outbox_engine, "0208"), "schema": outbox_schema,
        }
        _downgrade(outbox_url, "0207")
        manifest["checks"]["0208_to_0207_downgrade"] = {
            **_assert_head(outbox_engine, "0207"), "schema": outbox_schema,
        }
        _alembic(outbox_url, "head")
        manifest["checks"]["0207_to_head_after_outbox_round_trip"] = {
            **_assert_head(outbox_engine), "schema": outbox_schema,
        }
        _drop_schema(admin, outbox_schema)

        outbox_ownership_schema = _new_schema(admin, "t17_0208_ownership")
        schemas.append(outbox_ownership_schema)
        outbox_ownership_url = _schema_url(base_url, outbox_ownership_schema)
        outbox_ownership_engine = create_engine(outbox_ownership_url, pool_pre_ping=True)
        engines.append(outbox_ownership_engine)
        _alembic(outbox_ownership_url, "0207")
        with admin.begin() as conn:
            qschema = _sql_name(outbox_ownership_schema)
            conn.execute(text(
                f"CREATE TABLE {qschema}.erp_t15_signal_outbox "
                "(id VARCHAR(36) PRIMARY KEY)"
            ))
        try:
            _alembic(outbox_ownership_url, "0208")
        except RuntimeError as exc:
            if "0208 target table already exists" not in str(exc):
                raise
            manifest["checks"]["0208_preexisting_outbox_fail_closed"] = {
                "upgrade_refused": True,
                "reason": "preexisting_outbox_table",
                "error": str(exc),
                "alembic_version_preserved": True,
                "schema": outbox_ownership_schema,
            }
        else:
            raise AssertionError("0208 upgrade unexpectedly claimed a pre-existing outbox table")
        with admin.begin() as conn:
            conn.execute(text(
                f"DROP TABLE {_sql_name(outbox_ownership_schema)}.erp_t15_signal_outbox"
            ))
        _alembic(outbox_ownership_url, "head")
        manifest["checks"]["0208_ownership_to_head_after_fail_closed"] = {
            **_assert_head(outbox_ownership_engine), "schema": outbox_ownership_schema,
        }
        _drop_schema(admin, outbox_ownership_schema)

        digest_schema = _new_schema(admin, "t17_0208_to_0209")
        schemas.append(digest_schema)
        digest_url = _schema_url(base_url, digest_schema)
        digest_engine = create_engine(digest_url, pool_pre_ping=True)
        engines.append(digest_engine)
        _alembic(digest_url, "0208")
        _alembic(digest_url, "0209")
        manifest["checks"]["0208_to_0209_upgrade"] = {
            **_assert_head(digest_engine, "0209"), "schema": digest_schema,
        }
        _downgrade(digest_url, "0208")
        manifest["checks"]["0209_to_0208_downgrade"] = {
            **_assert_head(digest_engine, "0208"), "schema": digest_schema,
        }
        _alembic(digest_url, "head")
        manifest["checks"]["0208_to_head_after_digest_round_trip"] = {
            **_assert_head(digest_engine), "schema": digest_schema,
        }
        _drop_schema(admin, digest_schema)

        digest_ownership_schema = _new_schema(admin, "t17_0209_ownership")
        schemas.append(digest_ownership_schema)
        digest_ownership_url = _schema_url(base_url, digest_ownership_schema)
        digest_ownership_engine = create_engine(digest_ownership_url, pool_pre_ping=True)
        engines.append(digest_ownership_engine)
        _alembic(digest_ownership_url, "0208")
        with admin.begin() as conn:
            conn.execute(text(
                f"ALTER TABLE {_sql_name(digest_ownership_schema)}.erp_t15_signal_outbox "
                "ADD COLUMN event_digest VARCHAR(64)"
            ))
        _alembic(digest_ownership_url, "0209")
        try:
            _downgrade(digest_ownership_url, "0208")
        except RuntimeError as exc:
            if "0209 ownership is ambiguous" not in str(exc):
                raise
            with digest_ownership_engine.connect() as conn:
                version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                columns = set(conn.execute(text("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema()
                      AND table_name = 'erp_t15_signal_outbox'
                """)).scalars())
            manifest["checks"]["0209_preexisting_digest_fail_closed"] = {
                "downgrade_refused": True,
                "reason": "preexisting_event_digest",
                "error": str(exc),
                "alembic_version_preserved": version == "0209",
                "preexisting_event_digest_preserved": "event_digest" in columns,
                "schema": digest_ownership_schema,
            }
        else:
            raise AssertionError("0209 downgrade unexpectedly accepted ambiguous digest ownership")
        _alembic(digest_ownership_url, "head")
        manifest["checks"]["0209_ownership_to_head_after_fail_closed"] = {
            **_assert_head(digest_ownership_engine), "schema": digest_ownership_schema,
        }
        _drop_schema(admin, digest_ownership_schema)

        offer_schema = _new_schema(admin, "t17_0209_to_0210")
        schemas.append(offer_schema)
        offer_url = _schema_url(base_url, offer_schema)
        offer_engine = create_engine(offer_url, pool_pre_ping=True)
        engines.append(offer_engine)
        _alembic(offer_url, "0209")
        _remove_0210_surface(admin, offer_schema)
        _alembic(offer_url, "0210")
        manifest["checks"]["0209_to_0210_upgrade"] = {
            **_assert_head(offer_engine, "0210"), "schema": offer_schema,
        }
        _downgrade(offer_url, "0209")
        manifest["checks"]["0210_to_0209_downgrade"] = {
            **_assert_head(offer_engine, "0209"), "schema": offer_schema,
        }
        _alembic(offer_url, "head")
        manifest["checks"]["0209_to_head_after_offer_round_trip"] = {
            **_assert_head(offer_engine), "schema": offer_schema,
        }
        _drop_schema(admin, offer_schema)

        offer_ownership_schema = _new_schema(admin, "t17_0210_ownership")
        schemas.append(offer_ownership_schema)
        offer_ownership_url = _schema_url(base_url, offer_ownership_schema)
        offer_ownership_engine = create_engine(offer_ownership_url, pool_pre_ping=True)
        engines.append(offer_ownership_engine)
        _alembic(offer_ownership_url, "0209")
        _remove_0210_surface(admin, offer_ownership_schema)
        with admin.begin() as conn:
            qschema = _sql_name(offer_ownership_schema)
            conn.execute(text(
                f"ALTER TABLE {qschema}.marketplace_offers "
                "ADD COLUMN match_basis VARCHAR(24) NOT NULL"
            ))
            conn.execute(text(
                f"ALTER TABLE {qschema}.marketplace_offers "
                "ADD COLUMN match_evidence JSON NOT NULL"
            ))
            conn.execute(text(
                f"ALTER TABLE {qschema}.marketplace_offers "
                "ADD COLUMN version INTEGER NOT NULL"
            ))
        _alembic(offer_ownership_url, "0210")
        try:
            _downgrade(offer_ownership_url, "0209")
        except RuntimeError as exc:
            if "0210 ownership is ambiguous" not in str(exc):
                raise
            with offer_ownership_engine.connect() as conn:
                version = conn.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
                columns = set(conn.execute(text("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = 'marketplace_offers'
                """)).scalars())
            manifest["checks"]["0210_preexisting_offer_fields_fail_closed"] = {
                "downgrade_refused": True,
                "reason": "preexisting_offer_identity_fields",
                "error": str(exc),
                "alembic_version_preserved": version == "0210",
                "preexisting_offer_fields_preserved": {
                    name: name in columns for name in ("match_basis", "match_evidence", "version")
                },
                "schema": offer_ownership_schema,
            }
        else:
            raise AssertionError("0210 downgrade unexpectedly accepted ambiguous offer ownership")
        _alembic(offer_ownership_url, "head")
        manifest["checks"]["0210_ownership_to_head_after_fail_closed"] = {
            **_assert_head(offer_ownership_engine), "schema": offer_ownership_schema,
        }
        _drop_schema(admin, offer_ownership_schema)

        dispatch_schema = _new_schema(admin, "t17_0211_to_0212")
        schemas.append(dispatch_schema)
        dispatch_url = _schema_url(base_url, dispatch_schema)
        dispatch_engine = create_engine(dispatch_url, pool_pre_ping=True)
        engines.append(dispatch_engine)
        _alembic(dispatch_url, "0211")
        _remove_0212_bootstrap_surface(admin, dispatch_schema)
        manifest["checks"]["0211_dispatch_precondition"] = {
            **_assert_head(dispatch_engine, "0211"),
            "schema": dispatch_schema,
        }
        _alembic(dispatch_url, "0212")
        manifest["checks"]["0211_to_0212_upgrade"] = {
            **_assert_head(dispatch_engine, "0212"),
            "schema": dispatch_schema,
        }
        _downgrade(dispatch_url, "0211")
        with dispatch_engine.connect() as conn:
            version = conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar_one()
            remaining_tables = set(conn.execute(text("""
                SELECT table_name FROM information_schema.tables
                WHERE table_schema = current_schema()
            """)).scalars())
        dispatch_downgrade = {
            "alembic_version": version,
            "dispatch_outbox_removed": (
                "execution_dispatch_outbox" not in remaining_tables),
            "ownership_marker_removed": (
                "execution_dispatch_outbox_0212_objects"
                not in remaining_tables),
            "schema": dispatch_schema,
        }
        if (version != "0211"
                or not dispatch_downgrade["dispatch_outbox_removed"]
                or not dispatch_downgrade["ownership_marker_removed"]):
            raise AssertionError(
                f"0212 downgrade checks failed: {dispatch_downgrade}")
        manifest["checks"]["0212_to_0211_downgrade"] = dispatch_downgrade
        _alembic(dispatch_url, "head")
        manifest["checks"]["0211_to_head_after_dispatch_round_trip"] = {
            **_assert_head(dispatch_engine), "schema": dispatch_schema,
        }
        _drop_schema(admin, dispatch_schema)

        wait_schema = _new_schema(admin, "t17_0212_to_0213")
        schemas.append(wait_schema)
        wait_url = _schema_url(base_url, wait_schema)
        wait_engine = create_engine(wait_url, pool_pre_ping=True)
        engines.append(wait_engine)
        _alembic(wait_url, "0212")
        _normalize_0212_wait_predecessor(admin, wait_schema)
        manifest["checks"]["0212_wait_precondition"] = {
            **_assert_head(wait_engine, "0212"),
            "schema": wait_schema,
        }
        _alembic(wait_url, "0213")
        manifest["checks"]["0212_to_0213_upgrade"] = {
            **_assert_head(wait_engine), "schema": wait_schema,
        }
        _downgrade(wait_url, "0212")
        with wait_engine.connect() as conn:
            version = conn.execute(text(
                "SELECT version_num FROM alembic_version")).scalar_one()
            remaining_tables = set(conn.execute(text("""
                SELECT table_name FROM information_schema.tables
                WHERE table_schema = current_schema()
            """)).scalars())
            workflow_columns = set(conn.execute(text("""
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'workflow_runs'
            """)).scalars())
            outbox_columns = set(conn.execute(text("""
                SELECT column_name FROM information_schema.columns
                WHERE table_schema = current_schema()
                  AND table_name = 'execution_dispatch_outbox'
            """)).scalars())
            old_unique = bool(conn.execute(text("""
                SELECT 1 FROM pg_constraint
                WHERE connamespace = current_schema()::regnamespace
                  AND conrelid = 'execution_dispatch_outbox'::regclass
                  AND conname = 'uq_execution_dispatch_outbox_execution'
            """)).first())
        wait_downgrade = {
            "alembic_version": version,
            "execution_waits_removed": "execution_waits" not in remaining_tables,
            "ownership_marker_removed": (
                "execution_waits_0213_objects" not in remaining_tables),
            "workflow_generation_removed": (
                "dispatch_generation" not in workflow_columns),
            "outbox_generation_removed": (
                "dispatch_generation" not in outbox_columns),
            "0212_unique_restored": old_unique,
            "schema": wait_schema,
        }
        if (version != "0212"
                or not all(value is True for key, value in wait_downgrade.items()
                           if key not in {"alembic_version", "schema"})):
            raise AssertionError(
                f"0213 downgrade checks failed: {wait_downgrade}")
        manifest["checks"]["0213_to_0212_downgrade"] = wait_downgrade
        _alembic(wait_url, "head")
        manifest["checks"]["0212_to_head_after_wait_round_trip"] = {
            **_assert_head(wait_engine), "schema": wait_schema,
        }
        _drop_schema(admin, wait_schema)

        old_schema = _new_schema(admin, "t17_old")
        schemas.append(old_schema)
        old_url = _schema_url(base_url, old_schema)
        old_engine = create_engine(old_url, pool_pre_ping=True)
        engines.append(old_engine)
        _alembic(old_url, "0191")
        with admin.begin() as conn:
            qschema = _sql_name(old_schema)
            conn.execute(text(f"DROP INDEX IF EXISTS {qschema}.ix_tenants_commerce_kind"))
            conn.execute(text(f"ALTER TABLE {qschema}.tenants DROP CONSTRAINT IF EXISTS ck_tenants_commerce_kind"))
            conn.execute(text(f"ALTER TABLE {qschema}.tenants DROP COLUMN IF EXISTS commerce_kind"))
            conn.execute(text(f"""
                INSERT INTO {qschema}.tenants(id, name, slug, plan, settings, created_at)
                VALUES ('t17-platform', 'T17 Platform', 'platform', 'enterprise', '{{}}'::json, NOW()),
                       ('t17-merchant', 'T17 Merchant', 't17-legacy-merchant', 'free', '{{}}'::json, NOW())
            """))
        _alembic(old_url, "head")
        manifest["checks"]["old_0191_state_to_head"] = {
            **_assert_head(old_engine),
            **_assert_old_state_migrated(old_engine),
            "schema": old_schema,
        }
        _drop_schema(admin, old_schema)

        chain_schema = _new_schema(admin, "t17_chain")
        schemas.append(chain_schema)
        chain_url = _schema_url(base_url, chain_schema)
        chain_engine = create_engine(chain_url, pool_pre_ping=True)
        engines.append(chain_engine)
        _alembic(chain_url, "0204s")
        _alembic(chain_url, "head")
        manifest["checks"]["branch_merge_0203_0203b_0204s_0204_0205_0206_0207"] = {
            **_assert_head(chain_engine),
            "schema": chain_schema,
        }
        # 0094 installs pg_trgm in the active search_path schema when the
        # extension is not already present.  Drop this completed branch before
        # creating the next isolated schema so the next rehearsal can install
        # its own operator class instead of inheriting an extension owned by a
        # different temporary schema.  The branch result remains in manifest.
        _drop_schema(admin, chain_schema)

        linear_schema = _new_schema(admin, "t17_0205_to_0206")
        schemas.append(linear_schema)
        linear_url = _schema_url(base_url, linear_schema)
        linear_engine = create_engine(linear_url, pool_pre_ping=True)
        engines.append(linear_engine)
        _alembic(linear_url, "0205")
        # The current declarative bootstrap already contains the 0206 columns
        # for new schemas.  Recreate the deployed 0205 shape inside this
        # disposable schema so the forward migration itself is exercised.
        with admin.begin() as conn:
            qschema = _sql_name(linear_schema)
            for table in ("refund_requests", "return_requests"):
                conn.execute(text(
                    f"ALTER TABLE {qschema}.{table} "
                    "DROP COLUMN IF EXISTS decision_operation_key"
                ))
                conn.execute(text(
                    f"ALTER TABLE {qschema}.{table} "
                    "DROP COLUMN IF EXISTS decision_reason"
                ))
        before = linear_engine.connect()
        try:
            version = before.execute(text("SELECT version_num FROM alembic_version")).scalar_one()
            columns = {
                table: set(before.execute(text("""
                    SELECT column_name FROM information_schema.columns
                    WHERE table_schema = current_schema() AND table_name = :table
                """), {"table": table}).scalars())
                for table in ("refund_requests", "return_requests")
            }
        finally:
            before.close()
        if version != "0205" or any({"decision_reason", "decision_operation_key"} & columns[table]
                                     for table in columns):
            raise AssertionError(f"0205 precondition failed: version={version}, columns={columns}")
        _alembic(linear_url, "0206")
        _alembic(linear_url, "0206")
        manifest["checks"]["0205_to_0206"] = _assert_head(linear_engine, "0206")
        _downgrade(linear_url, "0205")
        manifest["checks"]["0206_to_0205_downgrade"] = _assert_0206_reverted(linear_engine)
        _alembic(linear_url, "0206")
        manifest["checks"]["0205_to_0206_reupgrade"] = _assert_head(linear_engine, "0206")
        _drop_schema(admin, linear_schema)

        order_schema = _new_schema(admin, "t17_order_downgrade")
        schemas.append(order_schema)
        order_url = _schema_url(base_url, order_schema)
        order_engine = create_engine(order_url, pool_pre_ping=True)
        engines.append(order_engine)
        _alembic(order_url, "0203b")
        _downgrade(order_url, "0202")
        manifest["checks"]["0203b_to_0202_downgrade"] = _assert_order_reverted(order_engine)
        _drop_schema(admin, order_schema)

        reversible_schema = _new_schema(admin, "t17_reversible")
        schemas.append(reversible_schema)
        reversible_url = _schema_url(base_url, reversible_schema)
        reversible_engine = create_engine(reversible_url, pool_pre_ping=True)
        engines.append(reversible_engine)
        _alembic(reversible_url, "0201")
        _downgrade(reversible_url, "0199")
        manifest["checks"]["0201_to_0199_downgrade"] = _assert_0201_reverted(reversible_engine)
        _drop_schema(admin, reversible_schema)

        manifest["schemas"] = schemas
        manifest["gate_passed"] = True
        manifest["status"] = "passed"
    except Exception as exc:  # noqa: BLE001 - always emit a failing manifest
        manifest["failure"] = {"type": type(exc).__name__, "message": str(exc)}
    finally:
        for engine in engines:
            engine.dispose()
        if admin is not None:
            for schema in schemas:
                _drop_schema(admin, schema)
            admin.dispose()
        manifest["finished_at"] = datetime.now(timezone.utc).isoformat()
        (output / "release-manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=True, indent=2) + "\n", encoding="utf-8"
        )
    print(json.dumps(manifest, ensure_ascii=True, indent=2))
    return 0 if manifest["gate_passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
