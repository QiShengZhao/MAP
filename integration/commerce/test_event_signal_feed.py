"""Thor-owned Signals consumer tests; Commerce is represented by API DTOs."""
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from thor.engine.contracts import DomainPack
from integration.commerce.signal_feed import (
    SIGNAL_CANCEL_COUNT,
    SIGNAL_PRICE_CHANGES,
    SIGNAL_REFUNDED_CENTS,
    EventSignalFeed,
    build_event_signals,
)

pytestmark = pytest.mark.asyncio
BASE = datetime(2026, 8, 14, 12, 0, 0)


def event(event_id, event_type="order.refunded", payload=None, *, tenant="t1",
          created=None, published=None, status="published"):
    created = created or BASE
    published = published or (created if status == "published" else None)
    return {"id": event_id, "tenant_id": tenant, "event_type": event_type,
            "payload": payload or {}, "status": status,
            "created_at": created.isoformat(),
            "published_at": published.isoformat() if published else None}


class CatalogEvents:
    """Small implementation of the Commerce cursor contract for unit tests."""
    def __init__(self, rows=()):
        self.rows = list(rows)

    async def published_signal_events(self, *, after_published_at="",
                                      after_id="", limit=500):
        cursor = datetime.fromisoformat(after_published_at) if after_published_at else None
        rows = [row for row in self.rows if row["status"] == "published"]
        rows.sort(key=lambda row: (row["published_at"], row["id"]))
        if cursor:
            rows = [row for row in rows
                    if (datetime.fromisoformat(row["published_at"]) > cursor
                        or (datetime.fromisoformat(row["published_at"]) == cursor
                            and row["id"] > after_id))]
        page = rows[:limit]
        last = page[-1] if page else None
        return {"events": page, "has_more": len(rows) > limit,
                "next_published_at": last["published_at"] if last else None,
                "next_id": last["id"] if last else ""}


async def test_feed_reads_only_published_commerce_dtos():
    client = CatalogEvents([
        event("1", payload={"order_id": "o1", "refunded_cents": 500}),
        event("2", status="pending"),
        event("3", status="failed"),
    ])
    feed = EventSignalFeed()
    assert await feed.poll(client) == 1
    assert feed.signals("t1", now=BASE)[SIGNAL_REFUNDED_CENTS] == 500.0


async def test_cumulative_refunds_use_latest_value_per_order():
    client = CatalogEvents([
        event("1", payload={"order_id": "a", "refunded_cents": 5000},
              created=BASE - timedelta(hours=2)),
        event("2", payload={"order_id": "a", "refunded_cents": 8000},
              created=BASE - timedelta(hours=1)),
        event("3", payload={"order_id": "b", "refunded_cents": 2000},
              created=BASE - timedelta(hours=3)),
    ])
    feed = EventSignalFeed()
    await feed.poll(client)
    assert feed.signals("t1", now=BASE)[SIGNAL_REFUNDED_CENTS] == 10000.0


async def test_daily_signals_exclude_events_outside_short_window():
    client = CatalogEvents([
        event("1", "order.cancelled", created=BASE - timedelta(hours=2)),
        event("2", "order.cancelled", created=BASE - timedelta(days=2)),
        event("3", "price.changed", created=BASE - timedelta(hours=1)),
        event("4", "price.changed", created=BASE - timedelta(days=3)),
    ])
    feed = EventSignalFeed()
    await feed.poll(client)
    result = feed.signals("t1", now=BASE)
    assert result[SIGNAL_CANCEL_COUNT] == 1.0
    assert result[SIGNAL_PRICE_CHANGES] == 1.0


async def test_cursor_resumes_without_duplicates_including_timestamp_ties():
    client = CatalogEvents([event("b"), event("a")])
    feed = EventSignalFeed()
    assert await feed.poll(client, limit=1) == 1
    assert feed._cursor_id == "a"
    assert await feed.poll(client, limit=1) == 1
    assert feed._cursor_id == "b"
    assert await feed.poll(client, limit=1) == 0
    assert feed.signals("t1", now=BASE)[SIGNAL_CANCEL_COUNT] == 0.0


async def test_expired_events_are_evicted_and_tenants_are_isolated():
    client = CatalogEvents([
        event("old", payload={"order_id": "old", "refunded_cents": 9999},
              created=BASE - timedelta(days=9)),
        event("new", payload={"order_id": "new", "refunded_cents": 100}),
        event("other", payload={"order_id": "other", "refunded_cents": 700},
              tenant="t2"),
    ])
    feed = EventSignalFeed()
    await feed.poll(client)
    assert feed.signals("t1", now=BASE)[SIGNAL_REFUNDED_CENTS] == 100.0
    assert feed.signals("t2", now=BASE)[SIGNAL_REFUNDED_CENTS] == 700.0


def test_signal_contract_is_valid_and_boundary_has_no_cross_imports():
    pack = DomainPack(name="commerce", tools=(), signals=build_event_signals(),
                      playbooks=())
    assert {signal.name for signal in pack.signals} == {
        SIGNAL_REFUNDED_CENTS, SIGNAL_CANCEL_COUNT, SIGNAL_PRICE_CHANGES}

    root = Path(__file__).resolve().parents[2]
    feed_source = (root / "integration/commerce/signal_feed.py").read_text()
    catalog_source = (root / "MAPstore/services/shop_catalog/main.py").read_text()
    assert "from MAPstore." not in feed_source
    assert "integration.commerce.signal_feed" not in catalog_source
