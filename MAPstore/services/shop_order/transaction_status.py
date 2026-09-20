"""Order-owned, provider-neutral transaction read models.

These helpers deliberately describe only Order and fulfillment facts.  A
hosted checkout URL or a local order record is not evidence of a completed
provider payment, so callers must keep that distinction visible to buyers.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def _field(value: Any, name: str, default: Any = "") -> Any:
    if isinstance(value, dict):
        return value.get(name, default)
    return getattr(value, name, default)


def summarize_fulfillment(shipments: Iterable[Any]) -> dict[str, int | str]:
    """Return a stable aggregate without replacing authoritative order state.

    An order can have several packages.  The former order-list projection kept
    an arbitrary package's status, which made a partial delivery look complete
    or invisible depending on database row order.  This aggregate preserves
    that information for buyer-facing list and detail views.
    """
    rows = list(shipments)
    count = len(rows)
    statuses = [str(_field(row, "status", "")).lower() for row in rows]
    delivered = sum(status == "delivered" for status in statuses)
    active = sum(status in {"shipped", "in_transit", "out_for_delivery"}
                 for status in statuses)

    if not count:
        status = "not_shipped"
    elif delivered == count:
        status = "delivered"
    elif delivered:
        status = "partially_delivered"
    elif active:
        status = "in_transit"
    else:
        status = "preparing"

    return {
        "status": status,
        "shipment_count": count,
        "delivered_shipment_count": delivered,
        "active_shipment_count": active,
    }
