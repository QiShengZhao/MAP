"""二期批次 B · B8：领域事件的信封、死信与订单事件。

三个问题各自独立，但属同一类——**事件系统的可观测性**：

1. 信封没有时间戳/版本号/关联标识，下游只能拿收到的时刻当发生的时刻，排查只能
   靠时间对齐日志。
2. 重试耗尽的事件永久停在 ``failed``，不再被选中也没有告警，无声无息地不见了。
3. 订单只有 ``created`` / ``paid`` 两个事件，取消、发货、妥投、退款全是静默的，
   下游想知道一单发到哪一步只能轮询数据库。
"""
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select

from MAPstore.backend.domain import erp_models  # noqa: F401
from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from MAPstore.services.shop_erp import events as ev

pytestmark = pytest.mark.asyncio


def _session_for_stub(session):
    """让 publish_pending_events 用测试会话，而不是另开一个连接。"""
    @asynccontextmanager
    async def _stub(_db_name):
        yield session
    return _stub


# ------------------------------------------------------------ B8-2 信封
def test_envelope_carries_time_version_and_trace():
    """信封必须自带「什么时候发生的、按哪版解、哪次请求引发的」。"""
    from datetime import datetime

    class E:
        id, tenant_id, event_type = "e1", "t1", "order.shipped"
        aggregate_type, aggregate_id = "order", "o1"
        payload = {"order_no": "SHOP-1"}
        trace_id = "req-abc"
        created_at = datetime(2026, 8, 14, 10, 30, 0)

    env = ev.build_envelope(E())
    assert env["ts"] == "2026-08-14T10:30:00"
    assert env["schema_version"] == ev.SCHEMA_VERSION
    assert env["trace_id"] == "req-abc"
    # 既有字段一个都不能少——按老形状解析的消费者不该被这次改动打断
    for key in ("id", "tenant_id", "type", "aggregate_type", "aggregate_id",
                "payload"):
        assert key in env


def test_envelope_timestamp_is_when_it_happened_not_when_published():
    """``ts`` 取 created_at。

    重试或积压时，发生时刻与发布时刻可能差几小时。用发布时刻会让下游的时序
    推断全错——它会以为「发货」发生在「妥投」之后。
    """
    from datetime import datetime

    class E:
        id, tenant_id, event_type = "e2", "t1", "order.refunded"
        aggregate_type, aggregate_id = "order", "o2"
        payload, trace_id = {}, ""
        created_at = datetime(2026, 8, 1, 0, 0, 0)

    assert ev.build_envelope(E())["ts"].startswith("2026-08-01")


async def test_enqueue_records_the_request_trace(db_session):
    """入队时自动带上当前请求的关联标识，调用方不必逐层传参。"""
    from thor.platform.infra.trace import reset_trace_id, set_trace_id

    token = set_trace_id("req-xyz")
    try:
        await ev.enqueue_event(db_session, tenant_id="t-tr",
                               event_type="order.shipped",
                               idempotency_key="k-tr", payload={})
        await db_session.commit()
    finally:
        reset_trace_id(token)

    row = await db_session.scalar(select(ErpOutboxEvent).where(
        ErpOutboxEvent.idempotency_key == "k-tr"))
    assert row.trace_id == "req-xyz"


async def test_no_request_context_leaves_trace_empty(db_session):
    """后台任务没有请求上下文：留空，不编一个随机值。

    编一个会让「同一次请求」的语义失真——两条本该关联的事件拿到两个不同的 id，
    看起来像两次独立操作。
    """
    await ev.enqueue_event(db_session, tenant_id="t-nb",
                           event_type="inventory.adjusted",
                           idempotency_key="k-nb", payload={})
    await db_session.commit()
    row = await db_session.scalar(select(ErpOutboxEvent).where(
        ErpOutboxEvent.idempotency_key == "k-nb"))
    assert row.trace_id == ""


def test_trace_id_prefers_the_inbound_header():
    """上游传来的关联标识要沿用，自己另起一个等于把链路从中间截断。"""
    from thor.platform.infra.trace import trace_id_from_headers

    assert trace_id_from_headers({"x-request-id": "up-1"}) == "up-1"
    assert trace_id_from_headers({"x-correlation-id": "up-2"}) == "up-2"
    generated = trace_id_from_headers({})
    assert generated and len(generated) == 32      # 没有就生成一个


# ------------------------------------------------------------ B8-6 死信
async def test_exhausted_events_become_dead_letters(db_session, monkeypatch):
    """重试耗尽 → 进死信终态，而不是永久停在 failed。

    停在 failed 的行既不再被 ``attempts < max_attempts`` 选中，也不出现在任何
    列表里——事件丢了，而系统看起来一切正常。
    """
    e = ErpOutboxEvent(tenant_id="t-d", event_type="order.shipped",
                       idempotency_key="k-dead", payload={},
                       attempts=11, max_attempts=12)
    db_session.add(e)
    await db_session.commit()

    async def boom(*a, **kw):
        raise RuntimeError("redis down")
    monkeypatch.setattr(ev.redis_client, "publish", boom)
    monkeypatch.setattr(ev.db_mod, "session_for", _session_for_stub(db_session))

    await ev.publish_pending_events()
    await db_session.refresh(e)
    assert e.status == ev.DEAD, "重试耗尽却没进死信，事件会无声消失"
    assert e.attempts == 12
    assert "redis down" in e.last_error


async def test_events_with_retries_left_stay_retryable(db_session,
                                                       monkeypatch):
    """还有重试机会的失败不该被判死刑——退避后要再试。"""
    e = ErpOutboxEvent(tenant_id="t-r", event_type="order.shipped",
                       idempotency_key="k-retry", payload={},
                       attempts=0, max_attempts=12)
    db_session.add(e)
    await db_session.commit()

    async def boom(*a, **kw):
        raise RuntimeError("transient")
    monkeypatch.setattr(ev.redis_client, "publish", boom)
    monkeypatch.setattr(ev.db_mod, "session_for", _session_for_stub(db_session))

    await ev.publish_pending_events()
    await db_session.refresh(e)
    assert e.status == "failed" and e.status != ev.DEAD
    assert e.available_at is not None, "没有设退避时间，会被立刻重试打爆"


async def test_replay_puts_a_dead_letter_back_in_the_queue(db_session):
    """重投清零 attempts——不清，它一进队列就又被 attempts 上限挡住。"""
    e = ErpOutboxEvent(tenant_id="t-p", event_type="order.refunded",
                       idempotency_key="k-replay", payload={},
                       status=ev.DEAD, attempts=12, max_attempts=12)
    db_session.add(e)
    await db_session.commit()

    assert await ev.replay_event(db_session, e.id) is True
    await db_session.commit()
    await db_session.refresh(e)
    assert e.status == "pending" and e.attempts == 0
    # 幂等键不动：下游去重仍然有效，重投已消费过的事件不会重复处理
    assert e.idempotency_key == "k-replay"


async def test_replaying_a_live_event_is_refused(db_session):
    """只有死信能重投。把还在队列里的事件「重投」一次等于凭空多发一遍。"""
    e = ErpOutboxEvent(tenant_id="t-l", event_type="order.paid",
                       idempotency_key="k-live", payload={}, status="pending")
    db_session.add(e)
    await db_session.commit()
    assert await ev.replay_event(db_session, e.id) is False
    assert await ev.replay_event(db_session, "no-such-id") is False


# ------------------------------------------------------------ B8-3 订单事件
async def test_status_transition_records_a_domain_event(db_session):
    """状态机是唯一收口，事件在这里登记——14 个调用点不必各自记得发。"""
    from MAPstore.services.shop_order import order_statemachine as osm

    class FakeOrder:
        id, order_no, status = "o-9", "SHOP-9", osm.PAID
        tenant_id = seller_tenant_id = "t-e"
        total_cents, refunded_cents, currency = 1000, 0, "USD"

    osm._record_domain_event(db_session, FakeOrder(), osm.PAID, osm.SHIPPED,
                             "ship")
    pending = osm.take_pending_events(db_session)
    assert len(pending) == 1
    assert pending[0]["event_type"] == "order.shipped"
    assert pending[0]["payload"]["from_status"] == osm.PAID
    assert pending[0]["payload"]["partial"] is False
    # 取走即清空，不会被下一个请求重复发出
    assert osm.take_pending_events(db_session) == []


async def test_partial_states_are_flagged_in_the_payload(db_session):
    """部分发货/部分退款与整单同类型事件，靠 payload 区分。

    另起 order.partially_shipped 这样的类型，下游想订阅「发货了」就得同时订两
    个，漏一个就漏一半——类型表达「发生了什么」，程度放进 payload。
    """
    from MAPstore.services.shop_order import order_statemachine as osm

    class FakeOrder:
        id, order_no, status = "o-10", "SHOP-10", osm.PAID
        tenant_id = seller_tenant_id = "t-e"
        total_cents, refunded_cents, currency = 1000, 300, "USD"

    osm._record_domain_event(db_session, FakeOrder(), osm.PAID,
                             osm.PARTIALLY_REFUNDED, "partial refund")
    pending = osm.take_pending_events(db_session)
    assert pending[0]["event_type"] == "order.refunded"
    assert pending[0]["payload"]["partial"] is True
    assert pending[0]["payload"]["refunded_cents"] == 300


async def test_uninteresting_transitions_record_nothing(db_session):
    """不是每个状态都值得发事件——pending_payment → paid 已有 order.paid。"""
    from MAPstore.services.shop_order import order_statemachine as osm

    class FakeOrder:
        id, order_no, status = "o-11", "SHOP-11", osm.PENDING_PAYMENT
        tenant_id = seller_tenant_id = "t-e"
        total_cents, refunded_cents, currency = 1000, 0, "USD"

    osm._record_domain_event(db_session, FakeOrder(), osm.PENDING_PAYMENT,
                             osm.PAID, "webhook")
    assert osm.take_pending_events(db_session) == []


def test_every_meaningful_status_has_an_event_type():
    """状态集合与事件映射必须同步。

    这一批踩过四次同一个模式：加一个状态枚举值、散落的判据不报错只静默做错事。
    加了新状态却忘了配事件，下游会永远收不到那类变更——同样不会有人报错。
    """
    from MAPstore.services.shop_order import order_statemachine as osm

    must_emit = {osm.CANCELLED, osm.SHIPPED, osm.PARTIALLY_SHIPPED,
                 osm.DELIVERED, osm.REFUNDED, osm.PARTIALLY_REFUNDED}
    missing = must_emit - set(osm.STATUS_EVENTS)
    assert not missing, f"这些状态没有配领域事件：{sorted(missing)}"


# ------------------------------------------------------------ B8-5 价格事件
async def test_price_change_emits_an_event_with_both_sides(db_session):
    """事件要同时带旧值与新值。

    只带新值的话，下游想知道「涨了还是跌了、涨了多少」就得自己维护一份历史——
    而那正是发事件要替它省掉的事。审计日志里也没有旧值。
    """
    await ev.enqueue_price_changed(
        db_session, tenant_id="t-pc", product_id="p-1",
        old_cents=1999, new_cents=2499, currency="USD", source="manual")
    await db_session.commit()

    row = await db_session.scalar(select(ErpOutboxEvent).where(
        ErpOutboxEvent.event_type == "price.changed",
        ErpOutboxEvent.aggregate_id == "p-1"))
    assert row is not None, "价格变了却没发事件"
    assert row.payload["old_cents"] == 1999
    assert row.payload["new_cents"] == 2499
    assert row.payload["source"] == "manual"


async def test_unchanged_price_emits_nothing(db_session):
    """价格没变就不是变更。

    批量保存会把整张表原样写一遍，逐行发事件等于每次保存刷屏几千条，真正的
    变更淹没在里面——下游的告警也就跟着失效了。
    """
    await ev.enqueue_price_changed(
        db_session, tenant_id="t-pc2", product_id="p-2",
        old_cents=1999, new_cents=1999, source="batch")
    await db_session.commit()
    assert await db_session.scalar(select(ErpOutboxEvent).where(
        ErpOutboxEvent.aggregate_id == "p-2")) is None


async def test_price_events_dedupe_within_one_request(db_session):
    """同一次请求里重复调用只入队一条，但真实的来回改价各发各的。"""
    from thor.platform.infra.trace import reset_trace_id, set_trace_id

    token = set_trace_id("req-price")
    try:
        for _ in range(2):          # 同一请求重试
            await ev.enqueue_price_changed(
                db_session, tenant_id="t-pc3", product_id="p-3",
                old_cents=100, new_cents=200, source="manual")
        # A→B 之后又 B→A，是两次真实变更
        await ev.enqueue_price_changed(
            db_session, tenant_id="t-pc3", product_id="p-3",
            old_cents=200, new_cents=100, source="manual")
        await db_session.commit()
    finally:
        reset_trace_id(token)

    rows = list(await db_session.scalars(select(ErpOutboxEvent).where(
        ErpOutboxEvent.aggregate_id == "p-3")))
    assert len(rows) == 2, f"去重口径不对，落库 {len(rows)} 条"


async def test_variant_price_event_carries_the_variant(db_session):
    """规格价变更要能定位到 SKU，否则下游只知道「这个商品有个价变了」。"""
    await ev.enqueue_price_changed(
        db_session, tenant_id="t-pc4", product_id="p-4", variant_id="v-4",
        old_cents=500, new_cents=600, source="variant_update")
    await db_session.commit()
    row = await db_session.scalar(select(ErpOutboxEvent).where(
        ErpOutboxEvent.aggregate_id == "p-4"))
    assert row.payload["variant_id"] == "v-4"
