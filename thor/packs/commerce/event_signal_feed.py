"""B8 收尾：领域事件的第一个消费者——事件流 → agent Signals。

batchB-plan §10.1 的实测原话：「``erp:events:*`` 零订阅者——今天是
fire-and-forget 打进虚空」。B8-1~6 把发布侧修齐了（信封/DLQ/重投/三类
事件），但「Agent 钩子」的使命是给 Signals 供数，没有消费者它就没兑现。
本模块是那个消费者。

**消费 outbox 表（status=published），不订阅 Redis pub/sub**：pub/sub 对
没在听的消费者是丢失语义——进程重启期间发布的事件永远收不到；表轮询给
at-least-once + 断点续读，事件已经持久化在那里，不用白不用。低延迟的
Redis 订阅者以后按需另加，两者不冲突。

**``refunded_cents`` 是累计值，不能求和**：``order.refunded`` 的 payload
带的是订单累计已退金额（部分退款会发多条、数值递增）。按事件求和会把同
一笔退款重复计入——聚合必须按订单取时间上最新的一条。这类「口径错了不
报错、只是数字悄悄不对」正是批次 B 一路在修的缺陷模式。
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select

from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from thor.engine.contracts import SignalSpec

log = logging.getLogger("event-signal-feed")

DOMAIN = "commerce"

SIGNAL_REFUNDED_CENTS = "commerce.order.refunded_cents"
SIGNAL_CANCEL_COUNT = "commerce.order.cancel_count"
SIGNAL_PRICE_CHANGES = "commerce.pricing.change_count"

_WINDOW = timedelta(days=7)      # 保留窗（同时是 refunded 的口径窗）
_SHORT = timedelta(days=1)       # cancel / price 的口径窗


def build_event_signals() -> tuple[SignalSpec, ...]:
    """事件源信号的契约声明。三个都是 internal——outbox 是自家表。"""
    return (
        SignalSpec(name=SIGNAL_REFUNDED_CENTS, domain=DOMAIN, entity="order",
                   bucket="7d", unit="cents", agg="last", origin="internal",
                   source="metric_registry:refund_rate"),
        SignalSpec(name=SIGNAL_CANCEL_COUNT, domain=DOMAIN, entity="order",
                   bucket="1d", unit="count", agg="sum", origin="internal",
                   source="metric_registry:order_count"),
        SignalSpec(name=SIGNAL_PRICE_CHANGES, domain=DOMAIN, entity="product",
                   bucket="1d", unit="count", agg="sum", origin="internal",
                   source="metric_registry:funnel_click"),
    )


@dataclass(frozen=True)
class _Folded:
    ts: datetime
    event_type: str
    payload: dict


@dataclass
class EventSignalFeed:
    """断点续读的 outbox 消费者 + 每租户滚动窗聚合。

    游标取 ``published_at``（消费的是「已发布」这个事实），聚合窗口取
    ``created_at``（口径关心的是事件**发生**在窗口内——积压重发不该把
    上周的退款算进今天）。
    """

    _cursor: datetime | None = None
    _cursor_ids: set[str] = field(default_factory=set)
    _by_tenant: dict[str, list[_Folded]] = field(default_factory=dict)

    async def poll(self, db, limit: int = 500) -> int:
        stmt = select(ErpOutboxEvent).where(
            ErpOutboxEvent.status == "published")
        if self._cursor is not None:
            stmt = stmt.where(ErpOutboxEvent.published_at >= self._cursor)
        rows = (await db.scalars(
            stmt.order_by(ErpOutboxEvent.published_at, ErpOutboxEvent.id)
            .limit(limit))).all()

        folded = 0
        for event in rows:
            if event.id in self._cursor_ids:
                continue           # 游标边界上的重读（>= 语义的代价）
            ts = event.created_at or event.published_at
            self._by_tenant.setdefault(event.tenant_id, []).append(
                _Folded(ts=ts, event_type=event.event_type,
                        payload=dict(event.payload or {})))
            folded += 1

        if rows:
            newest = max(e.published_at for e in rows)
            self._cursor = newest
            self._cursor_ids = {e.id for e in rows
                                if e.published_at == newest}
            self._evict(newest)
        return folded

    def _evict(self, now: datetime) -> None:
        floor = now - _WINDOW
        for tenant, items in self._by_tenant.items():
            self._by_tenant[tenant] = [i for i in items if i.ts >= floor]

    def signals(self, tenant_id: str, *, now: datetime | None = None) -> dict:
        """当前窗口内的信号值（键 = 契约信号全名）。"""
        now = now or datetime.utcnow()
        items = self._by_tenant.get(tenant_id, ())

        # refunded_cents 累计值 → 每订单取最新一条，再跨订单求和
        latest_per_order: dict[str, tuple[datetime, int]] = {}
        cancel_count = 0
        price_changes = 0
        for item in items:
            if item.event_type == "order.refunded" \
                    and item.ts >= now - _WINDOW:
                order_id = str(item.payload.get("order_id", ""))
                cents = int(item.payload.get("refunded_cents", 0) or 0)
                known = latest_per_order.get(order_id)
                if known is None or item.ts >= known[0]:
                    latest_per_order[order_id] = (item.ts, cents)
            elif item.event_type == "order.cancelled" \
                    and item.ts >= now - _SHORT:
                cancel_count += 1
            elif item.event_type == "price.changed" \
                    and item.ts >= now - _SHORT:
                price_changes += 1

        return {
            SIGNAL_REFUNDED_CENTS: float(sum(
                cents for _, cents in latest_per_order.values())),
            SIGNAL_CANCEL_COUNT: float(cancel_count),
            SIGNAL_PRICE_CHANGES: float(price_changes),
        }


_feed: EventSignalFeed | None = None


def get_event_signal_feed() -> EventSignalFeed:
    global _feed
    if _feed is None:
        _feed = EventSignalFeed()
    return _feed


async def event_signal_feed_loop(poll_seconds: float = 5.0) -> None:
    """常驻消费循环（main.py 里 ``EVENT_SIGNAL_FEED_ENABLED`` 门控启动，
    与 outbox_loop 同款形状：异常只记日志，循环不死）。"""
    from thor_platform import db as db_mod
    from thor_platform.db_bindings import CATALOG

    feed = get_event_signal_feed()
    while True:
        try:
            async with db_mod.session_for(CATALOG) as db:
                await feed.poll(db)
        except Exception:  # noqa: BLE001
            log.exception("event signal feed poll failed")
        await asyncio.sleep(poll_seconds)
