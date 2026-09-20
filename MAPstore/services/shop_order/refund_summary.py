"""Buyer-safe, Order-owned refund read projection.

This module only summarizes durable Order records.  It never calls a payment
provider and deliberately omits provider identifiers, payment references, and
raw evidence.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def _field(value: Any, name: str, default: Any = "") -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def summarize_refunds(order: Any, request: Any | None,
                      receipts: Iterable[Any]) -> dict[str, Any]:
    """Separate buyer request state from provider-verified refund evidence."""
    currency = str(_field(order, "currency", "")).upper()
    verified = [
        receipt for receipt in receipts
        if str(_field(receipt, "status", "")).lower() == "succeeded"
        and str(_field(receipt, "currency", "")).upper() == currency
    ]
    cumulative = max(
        (max(0, int(_field(receipt, "cumulative_refunded_cents", 0) or 0))
         for receipt in verified),
        default=0,
    )
    requested_cents = max(0, int(_field(request, "amount_cents", 0) or 0))
    return {
        "currency": currency,
        "request": {
            "status": str(_field(request, "status", "none") or "none"),
            "requested_cents": requested_cents,
            "full_order_request": request is not None and requested_cents == 0,
        },
        "provider_verified": {
            "receipt_count": len(verified),
            "cumulative_refunded_cents": cumulative,
        },
    }
