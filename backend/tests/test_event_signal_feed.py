"""B8 收尾：事件 → Signals 消费者（packs/commerce/event_signal_feed.py）。

发布侧在 test_domain_events.py；这里测消费侧：只吃 published、断点续读、
累计口径（refunded_cents 按订单取末值）、双窗口、契约合法性。
"""
from datetime import datetime, timedelta

import pytest

from MAPstore.backend.domain import erp_models  # noqa: F401 —— 建表
from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from agent.engine.contracts import DomainPack
from MAPstore.packs.commerce.event_signal_feed import (SIGNAL_CANCEL_COUNT,
                                                  SIGNAL_PRICE_CHANGES,
                                                  SIGNAL_REFUNDED_CENTS,
                                                  EventSignalFeed,
                                                  build_event_signals)

pytestmark = pytest.mark.asyncio

BASE = datetime(2026, 8, 14, 12, 0, 0)


def _event(tenant="t1", etype="order.refunded", payload=None, *,
           status="published", created=None, published=None,
           key=None) -> ErpOutboxEvent:
    created = created or BASE
    return ErpOutboxEvent(
        tenant_id=tenant, event_type=etype, payload=payload or {},
        idempotency_key=key or f"{etype}:{id(payload)}:{created.isoformat()}",
        status=status, created_at=created,
        published_at=published or (created if status == "published" else None))


async def test_poll_consumes_only_published_rows(db_session):
    db_session.add_all([
        _event(payload={"order_id": "o1", "refunded_cents": 500}),
        _event(status="pending", key="p1"),
        _event(status="failed", key="f1"),
        _event(status="dead", key="d1"),
    ])
    await db_session.commit()

    feed = EventSignalFeed()
    assert await feed.poll(db_session) == 1
    out = feed.signals("t1", now=BASE)
    assert out[SIGNAL_REFUNDED_CENTS] == 500.0


async def test_refunded_takes_latest_cumulative_per_order(db_session):
    """payload 里的 refunded_cents 是累计值：同单两条（5000→8000）必须算
    8000 而不是 13000；不同订单之间才相加。"""
    db_session.add_all([
        _event(payload={"order_id": "o1", "refunded_cents": 5000},
               created=BASE - timedelta(hours=2), key="r1"),
        _event(payload={"order_id": "o1", "refunded_cents": 8000},
               created=BASE - timedelta(hours=1), key="r2"),
        _event(payload={"order_id": "o2", "refunded_cents": 2000},
               created=BASE - timedelta(hours=3), key="r3"),
    ])
    await db_session.commit()

    feed = EventSignalFeed()
    await feed.poll(db_session)
    out = feed.signals("t1", now=BASE)
    assert out[SIGNAL_REFUNDED_CENTS] == 10000.0


async def test_short_window_excludes_yesterdays_noise(db_session):
    db_session.add_all([
        _event(etype="order.cancelled", key="c1",
               created=BASE - timedelta(hours=2)),
        _event(etype="order.cancelled", key="c2",
               created=BASE - timedelta(days=2)),      # 超出 1d 窗
        _event(etype="price.changed", key="pc1",
               created=BASE - timedelta(hours=1)),
        _event(etype="price.changed", key="pc2",
               created=BASE - timedelta(days=3)),      # 超出 1d 窗
    ])
    await db_session.commit()

    feed = EventSignalFeed()
    await feed.poll(db_session)
    out = feed.signals("t1", now=BASE)
    assert out[SIGNAL_CANCEL_COUNT] == 1.0
    assert out[SIGNAL_PRICE_CHANGES] == 1.0


async def test_incremental_poll_resumes_from_cursor(db_session):
    db_session.add(_event(payload={"order_id": "o1", "refunded_cents": 100},
                          key="i1"))
    await db_session.commit()

    feed = EventSignalFeed()
    assert await feed.poll(db_session) == 1
    assert await feed.poll(db_session) == 0     # 无新行，游标挡住重复折叠

    db_session.add(_event(payload={"order_id": "o2", "refunded_cents": 200},
                          key="i2", created=BASE + timedelta(minutes=5),
                          published=BASE + timedelta(minutes=5)))
    await db_session.commit()
    assert await feed.poll(db_session) == 1     # 只折叠新行
    out = feed.signals("t1", now=BASE + timedelta(minutes=5))
    assert out[SIGNAL_REFUNDED_CENTS] == 300.0


async def test_events_older_than_window_are_evicted(db_session):
    db_session.add_all([
        _event(payload={"order_id": "old", "refunded_cents": 9999},
               created=BASE - timedelta(days=9), key="old",
               published=BASE - timedelta(days=9)),
        _event(payload={"order_id": "new", "refunded_cents": 100},
               created=BASE, key="new"),
    ])
    await db_session.commit()

    feed = EventSignalFeed()
    await feed.poll(db_session)
    out = feed.signals("t1", now=BASE)
    assert out[SIGNAL_REFUNDED_CENTS] == 100.0   # 9 天前的行既被剔除也超窗


async def test_tenants_do_not_leak_into_each_other(db_session):
    db_session.add_all([
        _event(tenant="t1", payload={"order_id": "a", "refunded_cents": 700},
               key="ta"),
        _event(tenant="t2", payload={"order_id": "b", "refunded_cents": 300},
               key="tb"),
    ])
    await db_session.commit()

    feed = EventSignalFeed()
    await feed.poll(db_session)
    assert feed.signals("t1", now=BASE)[SIGNAL_REFUNDED_CENTS] == 700.0
    assert feed.signals("t2", now=BASE)[SIGNAL_REFUNDED_CENTS] == 300.0


def test_event_signals_are_contract_valid_in_a_pack():
    """三个事件源信号能通过契约构造期校验并进入 DomainPack。"""
    pack = DomainPack(name="commerce", tools=(), signals=build_event_signals(),
                      playbooks=())
    assert {s.name for s in pack.signals} == {
        SIGNAL_REFUNDED_CENTS, SIGNAL_CANCEL_COUNT, SIGNAL_PRICE_CHANGES}
