"""Read-only owner DB proof for the commerce delivery release gate.

Explicit owner DSNs only; never fall back to the Platform/Agent database.
No addresses, provider payloads, or credentials leave these reads.
"""
from __future__ import annotations

import os
import re
from typing import Any

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine


class ReceiptError(ValueError):
    """Only fixed, secret-free validation messages may cross the CLI boundary."""


def require(condition: object, reason: str) -> None:
    if not condition:
        raise ReceiptError(reason)


def owner_url(owner: str) -> str:
    name = f"{owner.upper()}_DATABASE_ADMIN_URL"
    value = os.getenv(name, "")
    try:
        url = make_url(value)
        require(url.drivername == "postgresql+asyncpg", "invalid driver")
        require(url.database == f"shop_{owner}", "wrong owner database")
        require(bool(url.host), "missing host")
    except Exception:
        raise ReceiptError(f"{name} must explicitly address the dedicated shop_{owner} PostgreSQL database") from None
    return value


async def read_receipts(order_id: str) -> dict[str, Any]:
    """Read only this order's whitelisted facts in read-only transactions."""
    result: dict[str, Any] = {}
    # Validate both before opening either database.
    urls = {owner: owner_url(owner) for owner in ("order", "erp")}
    queries = {
        "order": {
            "order": """SELECT id, order_no, seller_tenant_id, status, currency,
                total_cents, refunded_cents, payment_provider, payment_ref,
                stripe_session_id, paid_at, upper(address->>'country') AS country
                FROM orders WHERE id=:id""",
            "webhooks": """SELECT event_id, event_type, order_id, order_no,
                checkout_session_id, payment_ref, verified_at, payload_sha256,
                processing_outcome, duplicate_count, delivery_count,
                payload_mismatch_count, processed_at
                FROM processed_webhook_events WHERE provider='stripe_shop' AND order_id=:id""",
            "refunds": """SELECT order_id, order_no, payment_ref, provider_refund_id,
                amount_cents, cumulative_refunded_cents, currency, status,
                provider_verified_at, verified_webhook_event_id, webhook_verified_at
                FROM payment_refund_receipts WHERE provider='stripe' AND order_id=:id""",
        },
        "erp": {
            "bookings": """SELECT order_id, tenant_id, customer_order_no,
                destination_country, service_code, tracking_no, payload_sha256,
                status, provider_accepted_at FROM erp_yunexpress_booking_receipts
                WHERE provider='yunexpress' AND order_id=:id""",
        },
    }
    for owner, url in urls.items():
        engine = create_async_engine(url, connect_args={"timeout": 10})
        try:
            async with engine.connect() as conn:
                async with conn.begin():
                    await conn.execute(text("SET TRANSACTION READ ONLY"))
                    await conn.execute(text("SET LOCAL statement_timeout = '10000'"))
                    for name, query in queries[owner].items():
                        rows = (await conn.execute(text(query), {"id": order_id})).mappings().all()
                        result[name] = [dict(row) for row in rows]
        except Exception:
            raise ReceiptError(f"{owner} receipt read-back failed; check owner schema and read permissions") from None
        finally:
            await engine.dispose()
    return result


def verify_receipts(facts: dict[str, Any], records: dict[str, Any]) -> None:
    orders = records.get("order", [])
    require(len(orders) == 1, "owner order evidence missing or ambiguous")
    order = orders[0]
    for key in ("order_no", "currency", "country", "total_cents"):
        require(order.get(key) == facts[key], f"owner order {key} mismatch")
    require(order.get("id") == facts["order_id"], "owner order ID mismatch")
    require(order.get("status") == "refunded" and order.get("paid_at"),
            "owner order has not completed payment and refund")
    require(order.get("refunded_cents") == facts["total_cents"], "owner refunded amount mismatch")
    require(order.get("payment_provider") == "stripe" and
            order.get("payment_ref") == facts["payment_intent_id"] and
            order.get("stripe_session_id") == facts["checkout_session_id"],
            "owner payment references mismatch")

    for kind in ("payment", "refund"):
        event_id = facts[f"{kind}_event_id"]
        rows = [r for r in records.get("webhooks", []) if r.get("event_id") == event_id]
        require(len(rows) == 1, f"{kind} signed webhook receipt missing")
        row = rows[0]
        require(row.get("order_id") == facts["order_id"] and
                row.get("payment_ref") == facts["payment_intent_id"], f"{kind} webhook binding mismatch")
        require(row.get("verified_at") and row.get("processed_at") and
                row.get("processing_outcome") == "processed" and
                re.fullmatch(r"[0-9a-f]{64}", str(row.get("payload_sha256", ""))) and
                row.get("payload_mismatch_count") == 0,
                f"{kind} webhook lacks successful immutable verification")
        if kind == "payment":
            require(row.get("event_type") in {"checkout.session.completed", "checkout.session.async_payment_succeeded"}
                    and row.get("checkout_session_id") == facts["checkout_session_id"],
                    "payment webhook checkout mismatch")
            require(row.get("duplicate_count", 0) >= 1 and row.get("delivery_count", 0) >= 2,
                    "payment webhook replay was not observed by Order")
        else:
            require(row.get("event_type") in {"charge.refunded", "refund.created", "refund.updated"},
                    "refund webhook type mismatch")

    refunds = [r for r in records.get("refunds", [])
               if r.get("provider_refund_id") == facts["refund_id"]]
    require(len(refunds) == 1, "settled refund receipt missing")
    refund = refunds[0]
    require(refund.get("order_no") == facts["order_no"] and
            refund.get("payment_ref") == facts["payment_intent_id"] and
            refund.get("currency") == facts["currency"] and
            refund.get("amount_cents") == facts["total_cents"] and
            refund.get("cumulative_refunded_cents") == facts["total_cents"] and
            refund.get("status") == "succeeded" and refund.get("provider_verified_at") and
            refund.get("verified_webhook_event_id") == facts["refund_event_id"] and
            refund.get("webhook_verified_at"), "refund receipt facts mismatch")

    bookings = [r for r in records.get("bookings", [])
                if r.get("tracking_no") == facts["tracking_number"]]
    require(len(bookings) == 1, "accepted YunExpress booking receipt missing")
    booking = bookings[0]
    require(booking.get("order_id") == facts["order_id"] and
            booking.get("tenant_id") == order.get("seller_tenant_id") and
            bool(order.get("seller_tenant_id")) and
            booking.get("customer_order_no") == facts["order_no"] and
            booking.get("destination_country") == facts["country"] and
            booking.get("service_code") == facts["service_code"] and
            booking.get("status") == "accepted" and booking.get("provider_accepted_at") and
            re.fullmatch(r"[0-9a-f]{64}", str(booking.get("payload_sha256", ""))),
            "YunExpress booking receipt facts mismatch")
