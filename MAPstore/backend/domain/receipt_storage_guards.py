"""PostgreSQL storage guards for commerce receipt evidence.

The receipt ORM models declare portable ``CHECK`` constraints so SQLite-based
development and unit tests reject malformed rows too.  PostgreSQL is the
production authority, however, and needs two additional properties that a
plain model cannot express:

* receipt rows are append-only; and
* an execution-origin refund receipt may receive its *first* verified webhook
  link without opening any other mutation path.

This module is deliberately independent from Alembic and from Agent imports.
It is used by migration ``0187`` and by the owner-scoped commerce schema
release runner.  Calling it for ``order`` or ``erp`` fails closed when that
owner's receipt table is absent, which prevents a release from silently
claiming the audit boundary was installed in the wrong physical database.
"""
from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from sqlalchemy import inspect, text


ORDER_DB = "order"
ERP_DB = "erp"
PAYMENT_TABLE = "payment_refund_receipts"
YUNEXPRESS_TABLE = "erp_yunexpress_booking_receipts"


# These expressions are portable SQL and are intentionally imported by the
# ORM models as their baseline checks.  PostgreSQL receives these *and* the
# stricter regex checks below, while SQLite reasonably keeps this portable
# subset because it has no compatible trigger/regex implementation.
PAYMENT_REFUND_RECEIPT_CHECKS: tuple[tuple[str, str], ...] = (
    (
        "ck_payment_refund_receipts_status_succeeded",
        "status = 'succeeded'",
    ),
    (
        "ck_payment_refund_receipts_source_allowed",
        "source IN ('order_execution', 'provider_webhook')",
    ),
    (
        "ck_payment_refund_receipts_currency_upper_iso",
        "length(currency) = 3 AND currency = upper(currency)",
    ),
    (
        "ck_payment_refund_receipts_references_required",
        "length(trim(tenant_id)) > 0 AND tenant_id = trim(tenant_id) AND "
        "length(trim(provider)) > 0 AND provider = trim(provider) AND "
        "provider = lower(provider) AND "
        "length(trim(provider_refund_id)) > 0 AND "
        "provider_refund_id = trim(provider_refund_id) AND "
        "length(trim(order_id)) > 0 AND order_id = trim(order_id) AND "
        "length(trim(order_no)) > 0 AND order_no = trim(order_no) AND "
        "length(trim(payment_ref)) > 0 AND payment_ref = trim(payment_ref) AND "
        "length(trim(idempotency_key)) > 0 AND "
        "idempotency_key = trim(idempotency_key)",
    ),
    (
        "ck_payment_refund_receipts_webhook_link_shape",
        "(verified_webhook_event_id = '' AND webhook_verified_at IS NULL) OR "
        "(length(trim(verified_webhook_event_id)) > 0 AND "
        "verified_webhook_event_id = trim(verified_webhook_event_id) AND "
        "webhook_verified_at IS NOT NULL)",
    ),
    (
        "ck_payment_refund_receipts_webhook_source_linked",
        "source <> 'provider_webhook' OR verified_webhook_event_id <> ''",
    ),
)


YUNEXPRESS_BOOKING_RECEIPT_CHECKS: tuple[tuple[str, str], ...] = (
    (
        "ck_erp_yunexpress_receipt_status_accepted",
        "status = 'accepted'",
    ),
    (
        "ck_erp_yunexpress_receipt_references_required",
        "length(trim(tenant_id)) > 0 AND tenant_id = trim(tenant_id) AND "
        "length(trim(batch_id)) > 0 AND batch_id = trim(batch_id) AND "
        "length(trim(saga_id)) > 0 AND saga_id = trim(saga_id) AND "
        "length(trim(order_id)) > 0 AND order_id = trim(order_id)",
    ),
    (
        "ck_erp_yunexpress_receipt_payload_hash_lower",
        "payload_sha256 = lower(payload_sha256)",
    ),
)


# PostgreSQL-only additions close format loopholes that cannot be represented
# with portable SQLite SQL.  ``[:graph:]`` means a non-empty printable,
# non-whitespace identifier.  It intentionally does not prescribe a Stripe-
# or YunExpress-specific prefix, so future provider-neutral references remain
# valid while whitespace/control-character injection is rejected at storage.
PAYMENT_REFUND_RECEIPT_POSTGRES_CHECKS: tuple[tuple[str, str], ...] = (
    (
        "ck_payment_refund_receipts_currency_iso4217",
        "currency ~ '^[A-Z]{3}$'",
    ),
    (
        "ck_payment_refund_receipts_provider_format",
        "provider ~ '^[a-z][a-z0-9_-]{0,31}$'",
    ),
    (
        "ck_payment_refund_receipts_reference_format",
        "tenant_id ~ '^[[:graph:]]+$' AND "
        "provider_refund_id ~ '^[[:graph:]]+$' AND "
        "order_id ~ '^[[:graph:]]+$' AND "
        "order_no ~ '^[[:graph:]]+$' AND "
        "payment_ref ~ '^[[:graph:]]+$' AND "
        "idempotency_key ~ '^[[:graph:]]+$' AND "
        "(verified_webhook_event_id = '' OR "
        "verified_webhook_event_id ~ '^[[:graph:]]+$')",
    ),
)


YUNEXPRESS_BOOKING_RECEIPT_POSTGRES_CHECKS: tuple[tuple[str, str], ...] = (
    (
        "ck_erp_yunexpress_receipt_country_iso3166",
        "destination_country ~ '^[A-Z]{2}$'",
    ),
    (
        "ck_erp_yunexpress_receipt_reference_format",
        "tenant_id ~ '^[[:graph:]]+$' AND "
        "batch_id ~ '^[[:graph:]]+$' AND "
        "saga_id ~ '^[[:graph:]]+$' AND "
        "order_id ~ '^[[:graph:]]+$' AND "
        "service_code ~ '^[[:graph:]]+$' AND "
        "customer_order_no ~ '^[[:graph:]]+$' AND "
        "tracking_no ~ '^[[:graph:]]+$'",
    ),
    (
        "ck_erp_yunexpress_receipt_payload_hash_sha256",
        "payload_sha256 ~ '^[0-9a-f]{64}$'",
    ),
)


_PAYMENT_TRIGGER = "payment_refund_receipt_immutable"
_PAYMENT_FUNCTION = "reject_payment_refund_receipt_rewrite_0187"
_YUNEXPRESS_TRIGGER = "erp_yunexpress_booking_receipt_immutable"
_YUNEXPRESS_FUNCTION = "reject_erp_yunexpress_booking_receipt_rewrite_0187"


def _payment_function_sql() -> str:
    """Return the narrow UPDATE/DELETE trigger for ORDER refund evidence."""
    return f"""
        CREATE OR REPLACE FUNCTION {_PAYMENT_FUNCTION}()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'payment refund receipts cannot be deleted';
          END IF;

          -- The only legal mutation is enriching a locally-executed receipt
          -- with the first separately verified webhook delivery.  All money,
          -- provider, identity and timestamp facts remain immutable.
          IF OLD.source = 'order_execution'
             AND OLD.verified_webhook_event_id = ''
             AND OLD.webhook_verified_at IS NULL
             AND NEW.verified_webhook_event_id <> ''
             AND NEW.webhook_verified_at IS NOT NULL
             AND NEW.id IS NOT DISTINCT FROM OLD.id
             AND NEW.tenant_id IS NOT DISTINCT FROM OLD.tenant_id
             AND NEW.provider IS NOT DISTINCT FROM OLD.provider
             AND NEW.provider_refund_id IS NOT DISTINCT FROM OLD.provider_refund_id
             AND NEW.order_id IS NOT DISTINCT FROM OLD.order_id
             AND NEW.order_no IS NOT DISTINCT FROM OLD.order_no
             AND NEW.payment_ref IS NOT DISTINCT FROM OLD.payment_ref
             AND NEW.amount_cents IS NOT DISTINCT FROM OLD.amount_cents
             AND NEW.cumulative_refunded_cents IS NOT DISTINCT FROM OLD.cumulative_refunded_cents
             AND NEW.currency IS NOT DISTINCT FROM OLD.currency
             AND NEW.idempotency_key IS NOT DISTINCT FROM OLD.idempotency_key
             AND NEW.status IS NOT DISTINCT FROM OLD.status
             AND NEW.source IS NOT DISTINCT FROM OLD.source
             AND NEW.provider_verified_at IS NOT DISTINCT FROM OLD.provider_verified_at
             AND NEW.created_at IS NOT DISTINCT FROM OLD.created_at
          THEN
            RETURN NEW;
          END IF;

          RAISE EXCEPTION
            'payment refund receipts are immutable except first verified webhook link';
        END;
        $$
    """


def _yunexpress_function_sql() -> str:
    """Return the append-only trigger for ERP carrier booking evidence."""
    return f"""
        CREATE OR REPLACE FUNCTION {_YUNEXPRESS_FUNCTION}()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF TG_OP = 'DELETE' THEN
            RAISE EXCEPTION 'YunExpress booking receipts cannot be deleted';
          END IF;
          RAISE EXCEPTION 'YunExpress booking receipts are append-only';
        END;
        $$
    """


_SPECS: dict[str, dict[str, Any]] = {
    ORDER_DB: {
        "table": PAYMENT_TABLE,
        "portable_checks": PAYMENT_REFUND_RECEIPT_CHECKS,
        "postgres_checks": PAYMENT_REFUND_RECEIPT_POSTGRES_CHECKS,
        "trigger": _PAYMENT_TRIGGER,
        "function": _PAYMENT_FUNCTION,
        "function_sql": _payment_function_sql,
    },
    ERP_DB: {
        "table": YUNEXPRESS_TABLE,
        "portable_checks": YUNEXPRESS_BOOKING_RECEIPT_CHECKS,
        "postgres_checks": YUNEXPRESS_BOOKING_RECEIPT_POSTGRES_CHECKS,
        "trigger": _YUNEXPRESS_TRIGGER,
        "function": _YUNEXPRESS_FUNCTION,
        "function_sql": _yunexpress_function_sql,
    },
}


def _names(spec: dict[str, Any]) -> tuple[str, ...]:
    return tuple(name for name, _sql in (
        *spec["portable_checks"], *spec["postgres_checks"]
    ))


def _requested_specs(db_name: str) -> tuple[tuple[str, dict[str, Any]], ...]:
    normalized = str(db_name or "").strip().lower()
    if normalized in {ORDER_DB, ERP_DB}:
        return ((normalized, _SPECS[normalized]),)
    if normalized in {"all", "commerce"}:
        return tuple(_SPECS.items())
    raise ValueError("receipt hardening owner must be order, erp, or all")


def _has_table(connection: Any, table: str) -> bool:
    return bool(inspect(connection).has_table(table))


def _check_names(connection: Any, table: str) -> set[str]:
    return {
        str(check["name"])
        for check in inspect(connection).get_check_constraints(table)
        if check.get("name")
    }


def _add_checks(connection: Any, table: str,
                checks: Iterable[tuple[str, str]]) -> list[str]:
    existing = _check_names(connection, table)
    added: list[str] = []
    for name, expression in checks:
        if name in existing:
            continue
        # Every table/constraint/expression above is a module-owned constant;
        # no user input reaches this DDL.
        connection.execute(text(
            f'ALTER TABLE "{table}" ADD CONSTRAINT "{name}" '
            f"CHECK ({expression})"))
        existing.add(name)
        added.append(name)
    return added


def _install_trigger(connection: Any, spec: dict[str, Any]) -> None:
    table = spec["table"]
    connection.execute(text(spec["function_sql"]()))
    connection.execute(text(
        f'DROP TRIGGER IF EXISTS "{spec["trigger"]}" ON "{table}"'))
    connection.execute(text(
        f'CREATE TRIGGER "{spec["trigger"]}" '
        f'BEFORE UPDATE OR DELETE ON "{table}" FOR EACH ROW '
        f'EXECUTE FUNCTION {spec["function"]}()'))


def apply_receipt_hardening_sync(connection: Any, db_name: str) -> dict[str, Any]:
    """Install audit constraints/triggers on one PostgreSQL owner database.

    ``connection`` is a synchronous SQLAlchemy Connection, including the one
    returned by Alembic's ``op.get_bind``.  It deliberately refuses a missing
    owner table on PostgreSQL; calling a release successful without its receipt
    evidence table would be a false audit claim.
    """
    requested = _requested_specs(db_name)
    if connection.dialect.name != "postgresql":
        return {
            "owner": str(db_name),
            "dialect": connection.dialect.name,
            "skipped": True,
            "tables": [],
        }

    summary: list[dict[str, Any]] = []
    for owner, spec in requested:
        table = spec["table"]
        if not _has_table(connection, table):
            raise RuntimeError(
                f"{owner} receipt hardening requires table {table}")
        added = _add_checks(
            connection, table,
            (*spec["portable_checks"], *spec["postgres_checks"]),
        )
        _install_trigger(connection, spec)
        summary.append({
            "owner": owner,
            "table": table,
            "added_check_constraints": added,
            "trigger": spec["trigger"],
        })
    return {
        "owner": str(db_name),
        "dialect": "postgresql",
        "skipped": False,
        "tables": summary,
    }


def verify_receipt_hardening_sync(connection: Any, db_name: str) -> dict[str, Any]:
    """Return a serializable fail-closed readiness summary for one owner."""
    requested = _requested_specs(db_name)
    if connection.dialect.name != "postgresql":
        return {
            "owner": str(db_name),
            "dialect": connection.dialect.name,
            "skipped": True,
            "ok": False,
            "tables": [],
        }

    summary: list[dict[str, Any]] = []
    all_ok = True
    for owner, spec in requested:
        table = spec["table"]
        if not _has_table(connection, table):
            summary.append({
                "owner": owner,
                "table": table,
                "exists": False,
                "missing_check_constraints": list(_names(spec)),
                "trigger_present": False,
                "ok": False,
            })
            all_ok = False
            continue
        present_checks = _check_names(connection, table)
        missing = [name for name in _names(spec) if name not in present_checks]
        trigger_present = bool(connection.scalar(text("""
            SELECT EXISTS(
                SELECT 1
                FROM pg_trigger
                WHERE tgrelid = to_regclass(:relation)
                  AND tgname = :trigger_name
                  AND NOT tgisinternal
            )
        """), {
            "relation": f"public.{table}",
            "trigger_name": spec["trigger"],
        }))
        row_ok = not missing and trigger_present
        all_ok = all_ok and row_ok
        summary.append({
            "owner": owner,
            "table": table,
            "exists": True,
            "missing_check_constraints": missing,
            "trigger_present": trigger_present,
            "ok": row_ok,
        })
    return {
        "owner": str(db_name),
        "dialect": "postgresql",
        "skipped": False,
        "ok": all_ok,
        "tables": summary,
    }


def remove_receipt_hardening_sync(connection: Any, db_name: str) -> dict[str, Any]:
    """Remove only 0187 guards during an Alembic downgrade.

    The release runner never calls this.  It is intentionally tolerant of a
    missing table because a single legacy physical database may own only one
    of the two commerce domains while an operator rolls migrations back.
    """
    requested = _requested_specs(db_name)
    if connection.dialect.name != "postgresql":
        return {
            "owner": str(db_name),
            "dialect": connection.dialect.name,
            "skipped": True,
            "tables": [],
        }
    summary: list[dict[str, Any]] = []
    for owner, spec in requested:
        table = spec["table"]
        if not _has_table(connection, table):
            continue
        connection.execute(text(
            f'DROP TRIGGER IF EXISTS "{spec["trigger"]}" ON "{table}"'))
        connection.execute(text(
            f'DROP FUNCTION IF EXISTS {spec["function"]}()'))
        present = _check_names(connection, table)
        removed: list[str] = []
        for name in _names(spec):
            if name not in present:
                continue
            connection.execute(text(
                f'ALTER TABLE "{table}" DROP CONSTRAINT "{name}"'))
            removed.append(name)
        summary.append({"owner": owner, "table": table,
                        "removed_check_constraints": removed})
    return {
        "owner": str(db_name),
        "dialect": "postgresql",
        "skipped": False,
        "tables": summary,
    }


async def apply_receipt_hardening(conn: Any, db_name: str) -> dict[str, Any]:
    """Async wrapper used by the owner-scoped commerce release runner."""
    return await conn.run_sync(apply_receipt_hardening_sync, db_name)


async def verify_receipt_hardening(conn: Any, db_name: str) -> dict[str, Any]:
    """Async wrapper used by the owner-scoped commerce release runner."""
    return await conn.run_sync(verify_receipt_hardening_sync, db_name)
