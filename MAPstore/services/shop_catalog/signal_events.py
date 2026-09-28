"""Catalog compatibility RPC: ERP alone owns the published-event database."""
from datetime import datetime

from MAPstore.runtime.erp_events_client import commerce_erp_events_client


async def published_event_batch(*, after_published_at: datetime | None = None,
                                after_id: str = "", limit: int = 500) -> dict:
    return await commerce_erp_events_client._call(
        "POST", "/internal/erp/events/signals/published-events",
        json={"after_published_at": after_published_at.isoformat() if after_published_at else None,
              "after_id": after_id, "limit": limit})
