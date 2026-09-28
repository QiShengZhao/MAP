"""Storage-boundary coverage for ORDER/ERP receipt audit guards.

SQLite deliberately exercises the portable model checks and the 0187 migration
no-op path.  PostgreSQL-specific triggers and regular-expression checks are
covered when an explicitly isolated ``MAP_TEST_POSTGRESQL_URL`` is provided;
the test never guesses a development or production database URL.
"""
from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError

from MAPstore.backend.domain.commerce_order_models import (
    Order,
    PaymentRefundReceipt,
)
from MAPstore.backend.domain.fulfillment_saga_models import (
    ErpYunExpressBookingReceipt,
)
from MAPstore.backend.domain.receipt_storage_guards import (
    ERP_DB,
    ORDER_DB,
    PAYMENT_REFUND_RECEIPT_CHECKS,
    PAYMENT_REFUND_RECEIPT_POSTGRES_CHECKS,
    YUNEXPRESS_BOOKING_RECEIPT_CHECKS,
    YUNEXPRESS_BOOKING_RECEIPT_POSTGRES_CHECKS,
    apply_receipt_hardening_sync,
    verify_receipt_hardening_sync,
)


ROOT = Path(__file__).resolve().parents[1]
_POSTGRES_URL = os.getenv("MAP_TEST_POSTGRESQL_URL", "")


def _config(db_path: Path) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    return config


def _model_check_names(table) -> set[str]:
    return {
        str(constraint.name)
        for constraint in table.constraints
        if constraint.name
    }


def _payment_values(*, suffix: str, **overrides):
    values = {
        "id": f"refund-{suffix}",
        "tenant_id": "tenant-1",
        "provider": "stripe",
        "provider_refund_id": f"re_{suffix}",
        "order_id": "order-1",
        "order_no": "SHOP-1",
        "payment_ref": "pi_1",
        "amount_cents": 10,
        "cumulative_refunded_cents": 10,
        "currency": "USD",
        "idempotency_key": f"map-refund-{suffix}",
        "status": "succeeded",
        "source": "order_execution",
        "provider_verified_at": datetime(2026, 9, 7, tzinfo=timezone.utc),
        "verified_webhook_event_id": "",
        "webhook_verified_at": None,
        "created_at": datetime(2026, 9, 7, tzinfo=timezone.utc),
    }
    values.update(overrides)
    return values


def _yunexpress_values(*, suffix: str, **overrides):
    values = {
        "id": f"yun-{suffix}",
        "tenant_id": "tenant-1",
        "batch_id": "batch-1",
        "saga_id": f"saga-{suffix}",
        "order_id": f"order-{suffix}",
        "provider": "yunexpress",
        "service_code": "YUN-EXPRESS",
        "customer_order_no": f"SHOP-{suffix}",
        "destination_country": "US",
        "tracking_no": f"YT{suffix}",
        "payload_sha256": "a" * 64,
        "provider_accepted_at": datetime(2026, 9, 7, tzinfo=timezone.utc),
        "status": "accepted",
        "created_at": datetime(2026, 9, 7, tzinfo=timezone.utc),
        "updated_at": datetime(2026, 9, 7, tzinfo=timezone.utc),
    }
    values.update(overrides)
    return values


def test_models_declare_portable_receipt_constraints():
    """The SQLite-compatible model contract stays aligned with 0187 DDL."""
    payment_names = _model_check_names(PaymentRefundReceipt.__table__)
    yunexpress_names = _model_check_names(ErpYunExpressBookingReceipt.__table__)
    assert {name for name, _sql in PAYMENT_REFUND_RECEIPT_CHECKS} <= payment_names
    assert {name for name, _sql in YUNEXPRESS_BOOKING_RECEIPT_CHECKS} <= yunexpress_names


def test_portable_payment_receipt_checks_reject_invalid_sqlite_rows():
    engine = create_engine("sqlite://")
    try:
        Order.__table__.create(engine)
        PaymentRefundReceipt.__table__.create(engine)
        with engine.begin() as conn:
            conn.execute(Order.__table__.insert().values(
                id="order-1", tenant_id="tenant-1", user_id="buyer-1",
                order_no="SHOP-1"))
            conn.execute(PaymentRefundReceipt.__table__.insert().values(
                _payment_values(suffix="ok")))
            for suffix, overrides in (
                ("bad-status", {"status": "pending"}),
                ("bad-source", {"source": "manual"}),
                ("bad-currency", {"currency": "usd"}),
                ("bad-provider", {"provider": " Stripe "}),
                ("bad-webhook-source", {"source": "provider_webhook"}),
                ("bad-webhook-shape", {
                    "verified_webhook_event_id": "evt_1",
                    "webhook_verified_at": None,
                }),
            ):
                with pytest.raises(IntegrityError):
                    conn.execute(PaymentRefundReceipt.__table__.insert().values(
                        _payment_values(suffix=suffix, **overrides)))
    finally:
        engine.dispose()


def test_portable_yunexpress_receipt_checks_reject_invalid_sqlite_rows():
    engine = create_engine("sqlite://")
    try:
        ErpYunExpressBookingReceipt.__table__.create(engine)
        with engine.begin() as conn:
            conn.execute(ErpYunExpressBookingReceipt.__table__.insert().values(
                _yunexpress_values(suffix="ok")))
            for suffix, overrides in (
                ("bad-status", {"status": "booked"}),
                ("bad-saga", {"saga_id": ""}),
                ("bad-hash", {"payload_sha256": "A" * 64}),
            ):
                with pytest.raises(IntegrityError):
                    conn.execute(ErpYunExpressBookingReceipt.__table__.insert().values(
                        _yunexpress_values(suffix=suffix, **overrides)))
    finally:
        engine.dispose()


def test_0187_is_a_safe_sqlite_migration_noop(tmp_path, monkeypatch):
    """SQLite can traverse 0186 -> 0187 without pretending to enforce PG triggers."""
    db_path = tmp_path / "receipt-0186.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        with engine.begin() as conn:
            conn.execute(text("CREATE TABLE alembic_version (version_num VARCHAR(32) PRIMARY KEY)"))
            conn.execute(text("INSERT INTO alembic_version (version_num) VALUES ('0186')"))
            conn.execute(text("CREATE TABLE payment_refund_receipts (id VARCHAR(36) PRIMARY KEY)"))
            conn.execute(text("CREATE TABLE erp_yunexpress_booking_receipts (id VARCHAR(36) PRIMARY KEY)"))
        command.upgrade(_config(db_path), "0187")
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0187"
        command.downgrade(_config(db_path), "0186")
        with engine.connect() as conn:
            assert conn.scalar(text("SELECT version_num FROM alembic_version")) == "0186"
    finally:
        engine.dispose()


def _postgres_failure(conn, statement, params=None) -> None:
    """Assert one rejected statement without poisoning the outer PG transaction."""
    nested = conn.begin_nested()
    try:
        with pytest.raises(DBAPIError):
            conn.execute(statement, params or {})
    finally:
        nested.rollback()


@pytest.mark.skipif(
    not _POSTGRES_URL,
    reason="set MAP_TEST_POSTGRESQL_URL to run PostgreSQL receipt-trigger coverage",
)
def test_postgresql_receipt_guards_are_append_only_except_first_webhook_link():
    """Exercise the real trigger behavior in an isolated ephemeral schema."""
    engine = create_engine(_POSTGRES_URL)
    schema = f"receipt_guards_{uuid4().hex}"
    try:
        with engine.begin() as conn:
            conn.execute(text(f'CREATE SCHEMA "{schema}"'))
            conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
            conn.execute(text("""
                CREATE TABLE payment_refund_receipts (
                    id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36) NOT NULL,
                    provider VARCHAR(32) NOT NULL, provider_refund_id VARCHAR(128) NOT NULL,
                    order_id VARCHAR(36) NOT NULL, order_no VARCHAR(64) NOT NULL,
                    payment_ref VARCHAR(128) NOT NULL, amount_cents INTEGER NOT NULL,
                    cumulative_refunded_cents INTEGER NOT NULL, currency VARCHAR(8) NOT NULL,
                    idempotency_key VARCHAR(128) NOT NULL, status VARCHAR(32) NOT NULL,
                    source VARCHAR(32) NOT NULL, provider_verified_at TIMESTAMP NOT NULL,
                    verified_webhook_event_id VARCHAR(128) NOT NULL,
                    webhook_verified_at TIMESTAMP NULL, created_at TIMESTAMP NOT NULL
                )
            """))
            conn.execute(text("""
                CREATE TABLE erp_yunexpress_booking_receipts (
                    id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36) NOT NULL,
                    batch_id VARCHAR(36) NOT NULL, saga_id VARCHAR(36) NOT NULL,
                    order_id VARCHAR(64) NOT NULL, provider VARCHAR(32) NOT NULL,
                    service_code VARCHAR(128) NOT NULL, customer_order_no VARCHAR(64) NOT NULL,
                    destination_country VARCHAR(2) NOT NULL, tracking_no VARCHAR(128) NOT NULL,
                    payload_sha256 VARCHAR(64) NOT NULL,
                    provider_accepted_at TIMESTAMP NOT NULL, status VARCHAR(24) NOT NULL,
                    created_at TIMESTAMP NOT NULL, updated_at TIMESTAMP NOT NULL
                )
            """))
            assert apply_receipt_hardening_sync(conn, ORDER_DB)["skipped"] is False
            assert apply_receipt_hardening_sync(conn, ERP_DB)["skipped"] is False
            assert verify_receipt_hardening_sync(conn, ORDER_DB)["ok"] is True
            assert verify_receipt_hardening_sync(conn, ERP_DB)["ok"] is True

            conn.execute(text("""
                INSERT INTO payment_refund_receipts (
                    id, tenant_id, provider, provider_refund_id, order_id, order_no,
                    payment_ref, amount_cents, cumulative_refunded_cents, currency,
                    idempotency_key, status, source, provider_verified_at,
                    verified_webhook_event_id, webhook_verified_at, created_at
                ) VALUES (
                    'refund-1', 'tenant-1', 'stripe', 're_1', 'order-1', 'SHOP-1',
                    'pi_1', 10, 10, 'USD', 'map-refund-1', 'succeeded',
                    'order_execution', CURRENT_TIMESTAMP, '', NULL, CURRENT_TIMESTAMP
                )
            """))
            _postgres_failure(conn, text(
                "UPDATE payment_refund_receipts SET amount_cents = 9 WHERE id = 'refund-1'"))
            conn.execute(text("""
                UPDATE payment_refund_receipts
                SET verified_webhook_event_id = 'evt_1',
                    webhook_verified_at = CURRENT_TIMESTAMP
                WHERE id = 'refund-1'
            """))
            _postgres_failure(conn, text("""
                UPDATE payment_refund_receipts
                SET verified_webhook_event_id = 'evt_2'
                WHERE id = 'refund-1'
            """))
            _postgres_failure(conn, text(
                "DELETE FROM payment_refund_receipts WHERE id = 'refund-1'"))

            conn.execute(text("""
                INSERT INTO erp_yunexpress_booking_receipts (
                    id, tenant_id, batch_id, saga_id, order_id, provider,
                    service_code, customer_order_no, destination_country,
                    tracking_no, payload_sha256, provider_accepted_at, status,
                    created_at, updated_at
                ) VALUES (
                    'yun-1', 'tenant-1', 'batch-1', 'saga-1', 'order-1',
                    'yunexpress', 'YUN-EXPRESS', 'SHOP-1', 'US', 'YT1',
                    repeat('a', 64), CURRENT_TIMESTAMP, 'accepted',
                    CURRENT_TIMESTAMP, CURRENT_TIMESTAMP
                )
            """))
            _postgres_failure(conn, text("""
                UPDATE erp_yunexpress_booking_receipts
                SET tracking_no = 'YT2' WHERE id = 'yun-1'
            """))
            _postgres_failure(conn, text(
                "DELETE FROM erp_yunexpress_booking_receipts WHERE id = 'yun-1'"))
    finally:
        with engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA IF EXISTS "{schema}" CASCADE'))
        engine.dispose()


def test_postgresql_guard_contract_lists_format_constraints():
    """Keep explicit coverage for the audit constraints skipped by SQLite."""
    payment_names = {name for name, _sql in PAYMENT_REFUND_RECEIPT_POSTGRES_CHECKS}
    yunexpress_names = {name for name, _sql in YUNEXPRESS_BOOKING_RECEIPT_POSTGRES_CHECKS}
    assert {
        "ck_payment_refund_receipts_currency_iso4217",
        "ck_payment_refund_receipts_provider_format",
        "ck_payment_refund_receipts_reference_format",
    } <= payment_names
    assert {
        "ck_erp_yunexpress_receipt_country_iso3166",
        "ck_erp_yunexpress_receipt_reference_format",
        "ck_erp_yunexpress_receipt_payload_hash_sha256",
    } <= yunexpress_names
