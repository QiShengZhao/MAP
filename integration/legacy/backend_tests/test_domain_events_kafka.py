"""三期 3A1-2：outbox 发布循环加 Kafka sink（domain-events topic）双写。

覆盖交付要求列出的六件事：
1. 双写成功——两路都到（Redis 状态机 + kafka_published_at 都落）；
2. Kafka 失败不阻塞 Redis——Redis 仍发布成功，kafka_published_at 留空，
   Redis 侧的 attempts/last_error 不被 Kafka 异常牵连；
3. 独立重试推进位点——上一轮 Kafka 失败的行离开了
   publish_pending_events() 的选择范围（status 已经是 'published'），下一
   轮由 publish_pending_domain_events_to_kafka() 独立捞到并补齐；
4. flag 关 = 现状逐字节等价——不碰 Kafka producer、不碰 kafka_published_at，
   Redis 侧行为与升级前完全一致；
5. event_id 进 Kafka 消息——解码真实发出的 Avro 字节，event_id 等于 outbox
   行 id；
6. 影子对比工具（domain_events_shadow）对齐/不对齐两例。
"""
from contextlib import asynccontextmanager

import fastavro
import pytest

from MAPstore.core.config import settings
from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from MAPstore.runtime import domain_events as commerce_events
from MAPstore.services.shop_erp.domain_events_shadow import compare_domain_events_shadow
from MAPstore.services.shop_erp import events as ev

pytestmark = pytest.mark.asyncio


def _session_for_stub(session):
    """让 publish_pending_events / publish_pending_domain_events_to_kafka
    用测试会话，而不是另开一个连接（与 test_domain_events.py 同一手法）。"""
    @asynccontextmanager
    async def _stub(_db_name):
        yield session
    return _stub


class _FakeRegistry:
    """与 test_event_schema_v3.py 同款：按 schema 对象身份分配递增 id，模拟
    真实 Schema Registry 对同一 subject 多版本共存的行为，不需要真实网络。"""

    def __init__(self):
        self._by_identity: dict[int, int] = {}
        self._parsed: dict[int, dict] = {}
        self._next = 1

    async def register(self, subject, schema):
        key = id(schema)
        if key not in self._by_identity:
            sid = self._next
            self._next += 1
            self._by_identity[key] = sid
            self._parsed[sid] = fastavro.parse_schema(schema)
        return self._by_identity[key]

    async def get_schema(self, schema_id):
        return self._parsed[schema_id]


@pytest.fixture
def fake_registry(monkeypatch):
    reg = _FakeRegistry()
    monkeypatch.setattr(commerce_events, "registry", lambda: reg)
    return reg


@pytest.fixture(autouse=True)
def _clean_kafka_retry_state():
    """进程内存态的退避计数/下次重试时刻按测试隔离，避免用例间互相污染。"""
    ev._kafka_fail_counts.clear()
    ev._kafka_next_retry_at.clear()
    yield
    ev._kafka_fail_counts.clear()
    ev._kafka_next_retry_at.clear()


class _FakeProducer:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.sent: list[dict] = []

    async def send_and_wait(self, topic, value, key, headers):
        if self.fail:
            raise RuntimeError("kafka down")
        self.sent.append({"topic": topic, "value": value, "key": key,
                          "headers": dict(headers)})


def _fake_holder(producer):
    class _Holder:
        @classmethod
        async def get(cls):
            return producer
    return _Holder


async def _redis_ok(*a, **kw):
    return None


async def _make_event(db_session, *, idempotency_key: str, **over):
    defaults = dict(tenant_id="t-kafka", event_type="order.shipped",
                    payload={"order_no": "SO-1"})
    defaults.update(over)
    e = ErpOutboxEvent(idempotency_key=idempotency_key, **defaults)
    db_session.add(e)
    await db_session.commit()
    return e


# ------------------------------------------------------------ 1. 双写成功
async def test_dual_write_success_reaches_both_sides(db_session, monkeypatch,
                                                      fake_registry):
    e = await _make_event(db_session, idempotency_key="dual-ok")

    monkeypatch.setattr(ev.redis_client, "publish", _redis_ok)
    monkeypatch.setattr(ev.db_mod, "session_for", _session_for_stub(db_session))
    monkeypatch.setattr(settings, "COMMERCE_KAFKA_ENABLED", True)
    producer = _FakeProducer()
    monkeypatch.setattr(ev, "KafkaProducerHolder", _fake_holder(producer))

    published = await ev.publish_pending_events()
    assert published == 1

    await db_session.refresh(e)
    assert e.status == "published"
    assert e.kafka_published_at is not None
    assert len(producer.sent) == 1
    assert producer.sent[0]["topic"] == settings.COMMERCE_KAFKA_TOPIC_DOMAIN_EVENTS
    assert producer.sent[0]["key"] == b"t-kafka"


# ------------------------------------------------------------ 2. Kafka 失败不阻塞 Redis
async def test_kafka_failure_does_not_block_redis(db_session, monkeypatch,
                                                   fake_registry):
    e = await _make_event(db_session, idempotency_key="kafka-fail")

    monkeypatch.setattr(ev.redis_client, "publish", _redis_ok)
    monkeypatch.setattr(ev.db_mod, "session_for", _session_for_stub(db_session))
    monkeypatch.setattr(settings, "COMMERCE_KAFKA_ENABLED", True)
    producer = _FakeProducer(fail=True)
    monkeypatch.setattr(ev, "KafkaProducerHolder", _fake_holder(producer))

    published = await ev.publish_pending_events()
    assert published == 1        # Redis 路径完全不知道 Kafka 出了问题

    await db_session.refresh(e)
    assert e.status == "published"
    assert e.attempts == 1        # Redis 侧的 attempts 没有被 Kafka 失败牵连
    assert e.last_error == ""     # Redis 侧错误字段也没被 Kafka 异常污染
    assert e.kafka_published_at is None


# ------------------------------------------------------------ 3. 重试推进位点
async def test_kafka_retry_advances_checkpoint(db_session, monkeypatch,
                                               fake_registry):
    e = await _make_event(db_session, idempotency_key="kafka-retry")

    monkeypatch.setattr(ev.redis_client, "publish", _redis_ok)
    monkeypatch.setattr(ev.db_mod, "session_for", _session_for_stub(db_session))
    monkeypatch.setattr(settings, "COMMERCE_KAFKA_ENABLED", True)

    failing = _FakeProducer(fail=True)
    monkeypatch.setattr(ev, "KafkaProducerHolder", _fake_holder(failing))
    await ev.publish_pending_events()
    await db_session.refresh(e)
    assert e.status == "published"
    assert e.kafka_published_at is None

    # 该行已经离开 publish_pending_events() 的选择范围（WHERE status IN
    # ('pending','failed')，此刻是 'published'）——独立重试通路才是唯一还
    # 能捞到它的地方。清掉进程内退避时刻，模拟"已经到了下次重试时刻"。
    ev._kafka_next_retry_at.pop(e.id, None)
    recovering = _FakeProducer(fail=False)
    monkeypatch.setattr(ev, "KafkaProducerHolder", _fake_holder(recovering))

    sent = await ev.publish_pending_domain_events_to_kafka()
    assert sent == 1
    await db_session.refresh(e)
    assert e.kafka_published_at is not None
    assert e.status == "published"   # Redis 状态没有被重试通路碰过
    assert len(recovering.sent) == 1


# ------------------------------------------------------------ 4. flag 关 = 现状不变
async def test_flag_off_matches_pre_dual_write_behavior(db_session,
                                                         monkeypatch):
    assert settings.COMMERCE_KAFKA_ENABLED is False  # 默认值本身没被动过
    e = await _make_event(db_session, idempotency_key="flag-off")

    called = {"n": 0}

    class _BoomHolder:
        @classmethod
        async def get(cls):
            called["n"] += 1
            raise AssertionError("flag 关时不该碰 Kafka producer")

    monkeypatch.setattr(ev.redis_client, "publish", _redis_ok)
    monkeypatch.setattr(ev.db_mod, "session_for", _session_for_stub(db_session))
    monkeypatch.setattr(ev, "KafkaProducerHolder", _BoomHolder)

    published = await ev.publish_pending_events()
    assert published == 1
    assert called["n"] == 0

    await db_session.refresh(e)
    assert e.status == "published"
    assert e.kafka_published_at is None

    # 独立重试通路 flag 关时也是纯 no-op：函数入口就短路，不查库、不碰
    # producer。
    sent = await ev.publish_pending_domain_events_to_kafka()
    assert sent == 0
    assert called["n"] == 0


# ------------------------------------------------------------ 5. event_id 进 Kafka 消息
async def test_event_id_is_carried_in_kafka_message(db_session, monkeypatch,
                                                     fake_registry):
    e = await _make_event(db_session, idempotency_key="event-id-check")

    monkeypatch.setattr(ev.redis_client, "publish", _redis_ok)
    monkeypatch.setattr(ev.db_mod, "session_for", _session_for_stub(db_session))
    monkeypatch.setattr(settings, "COMMERCE_KAFKA_ENABLED", True)
    producer = _FakeProducer()
    monkeypatch.setattr(ev, "KafkaProducerHolder", _fake_holder(producer))

    await ev.publish_pending_events()
    assert len(producer.sent) == 1
    sent = producer.sent[0]

    decoded = await commerce_events.avro_decode(sent["value"])
    assert decoded["event_id"] == e.id
    assert sent["headers"]["event-id"] == e.id.encode()


# ------------------------------------------------------------ 6. 影子对比工具
def test_shadow_comparison_reports_ok_when_aligned():
    outbox_rows = [
        {"id": "e1", "event_type": "order.shipped", "tenant_id": "t1",
         "aggregate_type": "order", "aggregate_id": "o1",
         "payload": {"a": 1}},
    ]
    kafka_records = [
        {"event_id": "e1", "event_type": "order.shipped", "tenant_id": "t1",
         "aggregate_type": "order", "aggregate_id": "o1",
         "payload": '{"a": 1}'},
    ]
    report = compare_domain_events_shadow(outbox_rows, kafka_records)
    assert report["ok"] is True
    assert report["total_outbox"] == 1
    assert report["total_kafka"] == 1
    assert report["matched"] == 1
    assert report["missing_in_kafka"] == []
    assert report["missing_in_outbox"] == []
    assert report["mismatched_fields"] == {}


def test_shadow_comparison_reports_drift_when_misaligned():
    outbox_rows = [
        {"id": "e1", "event_type": "order.shipped", "tenant_id": "t1",
         "aggregate_type": "order", "aggregate_id": "o1",
         "payload": {"a": 1}},
        {"id": "e2", "event_type": "order.paid", "tenant_id": "t1",
         "aggregate_type": "order", "aggregate_id": "o2", "payload": {}},
    ]
    kafka_records = [
        # e1 到了，但 aggregate_id / payload 都跟 outbox 侧不一致。
        {"event_id": "e1", "event_type": "order.shipped", "tenant_id": "t1",
         "aggregate_type": "order", "aggregate_id": "WRONG",
         "payload": '{"a": 2}'},
        # e3 是 outbox 侧不存在的（Kafka 侧多出来的记录）。
        {"event_id": "e3", "event_type": "order.paid", "tenant_id": "t1",
         "aggregate_type": "order", "aggregate_id": "o3", "payload": "{}"},
        # e2 没有出现在 kafka_records 里——outbox 有、Kafka 没有。
    ]
    report = compare_domain_events_shadow(outbox_rows, kafka_records)
    assert report["ok"] is False
    assert report["missing_in_kafka"] == ["e2"]
    assert report["missing_in_outbox"] == ["e3"]
    assert report["matched"] == 0
    assert "e1" in report["mismatched_fields"]
    assert "aggregate_id" in report["mismatched_fields"]["e1"]
    assert "payload" in report["mismatched_fields"]["e1"]
