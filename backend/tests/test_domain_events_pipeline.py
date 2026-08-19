"""三期 3A domain-events 通路收口：3A1-3（影子对比调度）+ 3A2-6（连续摄取）。

覆盖交付要求列出的两类东西：

1. bridge 常驻模式（``analytics.ingest.domain_events_bridge``）的位点语义
   ——``_process_batch``（写失败不提交、DLQ 落入、空批不提交）+
   ``_run_once``（flag 关不连 Kafka、心跳）+ ``bridge_loop``（flag 关时的
   退避周期）。不重新测 ``run_bridge_once``（一次性模式）——3A2-3 交付时
   已用真机验证过，行为本次未改动。

2. 影子对比调度（``app.eventbus.domain_events_shadow``）——一致/不一致两例
   的完整 tick（真查库 + 真渲染报告文件）+ flag 关不跑 + 报告渲染/追加。
   不重复测 ``compare_domain_events_shadow`` 纯函数本身的对齐/错位判定——
   那两例已经在 ``test_domain_events_kafka.py`` 覆盖过了，本文件只测
   "调度怎么调用它、报告怎么落盘"。
"""
import json
from contextlib import asynccontextmanager
from datetime import datetime

import pytest

pytestmark = pytest.mark.asyncio


class _StopLoop(Exception):
    """测试专用哨兵：让常驻 while True 循环在可控的一轮之后退出。"""


# ============================================================== bridge 常驻模式


class _FakeMsg:
    def __init__(self, value: bytes = b"", key: bytes = b"tenant-1"):
        self.value = value
        self.key = key
        self.topic = "domain-events"
        self.partition = 0
        self.offset = 1
        self.headers = []


class _FakeConsumer:
    """``_process_batch`` 只用到 ``commit()``——够用，不需要模拟真实
    aiokafka Consumer 的其余接口。"""

    def __init__(self):
        self.committed = 0

    async def commit(self):
        self.committed += 1


class _FakeProducer:
    def __init__(self, fail: bool = False):
        self.fail = fail
        self.sent: list[dict] = []

    async def send_and_wait(self, topic, value, key):
        if self.fail:
            raise RuntimeError("kafka down")
        self.sent.append({"topic": topic, "value": value, "key": key})


async def test_process_batch_forwards_and_commits_on_success(monkeypatch):
    """整批解码+转发都成功 -> 转发到 BRIDGED_TOPIC，位点提交。"""
    from analytics.ingest import domain_events_bridge as bridge
    from app.eventbus import avro_serde

    async def _fake_decode(value):
        return {"event_id": "e1", "event_type": "order.shipped"}
    monkeypatch.setattr(avro_serde, "avro_decode", _fake_decode)

    consumer, producer = _FakeConsumer(), _FakeProducer()
    msg = _FakeMsg(value=b"avro-bytes", key=b"t-1")
    batch = {("domain-events", 0): [msg]}

    await bridge._process_batch(consumer, producer, batch)

    assert consumer.committed == 1
    assert len(producer.sent) == 1
    assert producer.sent[0]["topic"] == bridge.BRIDGED_TOPIC
    assert producer.sent[0]["key"] == b"t-1"
    assert json.loads(producer.sent[0]["value"])["event_id"] == "e1"


async def test_process_batch_does_not_commit_when_forward_fails(monkeypatch):
    """写目标 topic 失败 -> 异常冒泡、位点不提交（重启/重连后重新消费这批,
    宁可重复不可丢失）。"""
    from analytics.ingest import domain_events_bridge as bridge
    from app.eventbus import avro_serde

    async def _fake_decode(value):
        return {"event_id": "e1"}
    monkeypatch.setattr(avro_serde, "avro_decode", _fake_decode)

    consumer, producer = _FakeConsumer(), _FakeProducer(fail=True)
    batch = {("domain-events", 0): [_FakeMsg()]}

    with pytest.raises(RuntimeError, match="kafka down"):
        await bridge._process_batch(consumer, producer, batch)

    assert consumer.committed == 0


async def test_process_batch_routes_decode_failures_to_dlq(monkeypatch):
    """一条解码失败进 DLQ，不拖累同批其余消息；整批处理完（含 DLQ）之后
    仍然提交位点——DLQ 落入本身就算"已处理"。"""
    from analytics.ingest import domain_events_bridge as bridge
    from app.eventbus import avro_serde, dlq as dlq_mod

    async def _flaky_decode(value):
        if value == b"bad":
            raise ValueError("not confluent wire format")
        return {"event_id": "good-1"}
    monkeypatch.setattr(avro_serde, "avro_decode", _flaky_decode)

    dlq_calls = []

    async def _fake_dlq(msg, error, group):
        dlq_calls.append((msg, str(error), group))
    monkeypatch.setattr(dlq_mod, "send_to_dlq", _fake_dlq)

    consumer, producer = _FakeConsumer(), _FakeProducer()
    bad_msg, good_msg = _FakeMsg(value=b"bad"), _FakeMsg(value=b"good")
    batch = {("domain-events", 0): [bad_msg, good_msg]}

    await bridge._process_batch(consumer, producer, batch)

    assert len(dlq_calls) == 1
    assert dlq_calls[0][0] is bad_msg
    assert "not confluent wire format" in dlq_calls[0][1]
    assert dlq_calls[0][2] == bridge.GROUP
    assert len(producer.sent) == 1           # 好消息照样转发
    assert consumer.committed == 1           # 整批（含 DLQ）处理完仍提交


async def test_process_batch_empty_batch_does_not_commit():
    """空批（getmany 超时无消息）不该提交——没有任何东西需要"确认已处理"。"""
    from analytics.ingest import domain_events_bridge as bridge

    consumer, producer = _FakeConsumer(), _FakeProducer()
    await bridge._process_batch(consumer, producer, {})
    assert consumer.committed == 0


async def test_run_once_flag_off_never_touches_kafka(monkeypatch):
    """flag 关闭 -> _run_once 立即返回，连 AIOKafkaConsumer 都不实例化。"""
    from analytics.ingest import domain_events_bridge as bridge
    from app.config import settings

    monkeypatch.setattr(settings, "DOMAIN_EVENTS_BRIDGE_ENABLED", False)

    class _BoomConsumer:
        def __init__(self, *a, **kw):
            raise AssertionError("flag 关时不该连接 Kafka")

    monkeypatch.setattr("aiokafka.AIOKafkaConsumer", _BoomConsumer)

    await bridge._run_once()  # 不抛异常 = 确实没走到 AIOKafkaConsumer(...)


class _FakeAioConsumer:
    """模拟常驻循环两轮：第一轮空批（触发一次心跳判断），第二轮抛
    ``_StopLoop`` 跳出 while True，交给测试的 ``pytest.raises`` 接住。"""

    def __init__(self, *topics, **kw):
        self.kw = kw
        self.calls = 0

    async def start(self):
        pass

    async def stop(self):
        pass

    async def getmany(self, timeout_ms=1000):
        self.calls += 1
        if self.calls == 1:
            return {}
        raise _StopLoop()


class _FakeAioProducer:
    def __init__(self, *a, **kw):
        pass

    async def start(self):
        pass

    async def stop(self):
        pass


async def test_run_once_beats_heartbeat_once_per_tick_when_enabled(monkeypatch):
    """flag 开启 -> 第一轮循环无条件心跳一次；紧接着的第二轮（未过
    HEARTBEAT_INTERVAL_SEC）不重复心跳。"""
    from analytics.ingest import domain_events_bridge as bridge
    from app.config import settings
    from app.platform_services import pipeline_health as ph

    monkeypatch.setattr(settings, "DOMAIN_EVENTS_BRIDGE_ENABLED", True)
    monkeypatch.setattr("aiokafka.AIOKafkaConsumer", _FakeAioConsumer)
    monkeypatch.setattr("aiokafka.AIOKafkaProducer", _FakeAioProducer)

    beats = []

    async def _fake_beat(name, redis=None):
        beats.append(name)
    monkeypatch.setattr(ph, "beat", _fake_beat)

    with pytest.raises(_StopLoop):
        await bridge._run_once()

    assert beats == ["domain_events_bridge"]


async def test_bridge_loop_backoff_is_short_when_flag_off(monkeypatch):
    """flag 关闭时 bridge_loop 用短周期（30s）空转退避，不是常驻模式打开
    时的 5s 重连退避——两者语义不同，别混在一起。"""
    from analytics.ingest import domain_events_bridge as bridge
    from app.config import settings

    monkeypatch.setattr(settings, "DOMAIN_EVENTS_BRIDGE_ENABLED", False)

    sleeps = []

    async def _fake_sleep(sec):
        sleeps.append(sec)
        raise _StopLoop()
    monkeypatch.setattr(bridge.asyncio, "sleep", _fake_sleep)

    with pytest.raises(_StopLoop):
        await bridge.bridge_loop()

    assert sleeps == [30]


# ========================================================== 影子对比调度


@pytest.fixture(autouse=True)
def _reset_shadow_state():
    from app.eventbus import domain_events_shadow as shadow
    shadow._reset_for_tests()
    yield
    shadow._reset_for_tests()


def _session_for_stub(session):
    @asynccontextmanager
    async def _stub(_db_name):
        yield session
    return _stub


async def _make_outbox_event(db_session, *, idempotency_key: str,
                             kafka_published_at: datetime, **over):
    from MAPstore.backend.domain.erp_models import ErpOutboxEvent

    defaults = dict(tenant_id="t-shadow", event_type="order.shipped",
                    aggregate_type="order", aggregate_id="o1",
                    payload={"a": 1}, status="published",
                    kafka_published_at=kafka_published_at)
    defaults.update(over)
    e = ErpOutboxEvent(idempotency_key=idempotency_key, **defaults)
    db_session.add(e)
    await db_session.commit()
    return e


async def test_shadow_tick_flag_off_returns_none_and_touches_nothing(
        monkeypatch, tmp_path):
    """flag 关闭 -> 不消费 Kafka、不落任何报告文件。"""
    from app.eventbus import domain_events_shadow as shadow
    from app.config import settings

    monkeypatch.setattr(settings, "DOMAIN_EVENTS_SHADOW_REPORT_ENABLED", False)
    monkeypatch.setattr(shadow, "EVIDENCE_DIR", tmp_path)

    async def _boom_drain(**kw):
        raise AssertionError("flag 关时不该消费 Kafka")
    monkeypatch.setattr(shadow, "_drain_kafka", _boom_drain)

    report = await shadow.run_domain_events_shadow_tick()

    assert report is None
    assert list(tmp_path.glob("*.md")) == []


async def test_shadow_tick_reports_ok_when_aligned(db_session, monkeypatch,
                                                    tmp_path):
    """一致例：outbox 候选与 drain 出来的 Kafka 记录逐条对上 -> ok=True，
    报告文件真的落盘、心跳真的打。"""
    from app.eventbus import domain_events_shadow as shadow
    from app.config import settings

    monkeypatch.setattr(settings, "DOMAIN_EVENTS_SHADOW_REPORT_ENABLED", True)
    monkeypatch.setattr(shadow, "EVIDENCE_DIR", tmp_path)
    monkeypatch.setattr(shadow.db_mod, "session_for",
                        _session_for_stub(db_session))

    published_at = datetime(2026, 8, 17, 12, 0, 0)
    e = await _make_outbox_event(db_session, idempotency_key="shadow-aligned",
                                 kafka_published_at=published_at)

    async def _fake_drain(*, timeout_sec=shadow.DRAIN_TIMEOUT_SEC):
        return [{"event_id": e.id, "event_type": "order.shipped",
                 "tenant_id": "t-shadow", "aggregate_type": "order",
                 "aggregate_id": "o1", "payload": json.dumps({"a": 1})}]
    monkeypatch.setattr(shadow, "_drain_kafka", _fake_drain)

    beats = []

    async def _fake_beat(name, redis=None):
        beats.append(name)
    monkeypatch.setattr("app.platform_services.pipeline_health.beat",
                        _fake_beat)

    now = datetime(2026, 8, 17, 12, 30, 0)
    report = await shadow.run_domain_events_shadow_tick(now=now)

    assert report["ok"] is True
    assert report["matched"] == 1
    assert report["missing_in_kafka"] == []
    assert report["missing_in_outbox"] == []
    assert beats == ["domain_events_shadow"]
    assert shadow._last_window_end == now

    files = list(tmp_path.glob("domain-events-shadow-*.md"))
    assert len(files) == 1
    content = files[0].read_text(encoding="utf-8")
    assert "[matched]" in content
    assert "outbox candidates" in content


async def test_shadow_tick_reports_drift_when_kafka_side_missing(
        db_session, monkeypatch, tmp_path):
    """不一致例：outbox 有的事件，drain 到的 Kafka 侧记录里没有 -> ok=False
    且 missing_in_kafka 命中，报告文件标出 DRIFT。"""
    from app.eventbus import domain_events_shadow as shadow
    from app.config import settings

    monkeypatch.setattr(settings, "DOMAIN_EVENTS_SHADOW_REPORT_ENABLED", True)
    monkeypatch.setattr(shadow, "EVIDENCE_DIR", tmp_path)
    monkeypatch.setattr(shadow.db_mod, "session_for",
                        _session_for_stub(db_session))

    published_at = datetime(2026, 8, 17, 12, 0, 0)
    e = await _make_outbox_event(db_session, idempotency_key="shadow-drift",
                                 kafka_published_at=published_at)

    async def _fake_drain(*, timeout_sec=shadow.DRAIN_TIMEOUT_SEC):
        return []  # Kafka 侧空手而归——outbox 双写成功但没被消费到
    monkeypatch.setattr(shadow, "_drain_kafka", _fake_drain)

    async def _fake_beat(name, redis=None):
        return None
    monkeypatch.setattr("app.platform_services.pipeline_health.beat",
                        _fake_beat)

    now = datetime(2026, 8, 17, 12, 30, 0)
    report = await shadow.run_domain_events_shadow_tick(now=now)

    assert report["ok"] is False
    assert report["missing_in_kafka"] == [e.id]
    assert report["missing_in_outbox"] == []

    files = list(tmp_path.glob("domain-events-shadow-*.md"))
    assert len(files) == 1
    content = files[0].read_text(encoding="utf-8")
    assert "[DRIFT]" in content
    assert "missing_in_kafka: 1" in content


def test_write_evidence_report_appends_within_same_day(tmp_path, monkeypatch):
    """同一天多次 tick 追加进同一个文件（多个 section），不覆盖前一段。"""
    from app.eventbus import domain_events_shadow as shadow

    monkeypatch.setattr(shadow, "EVIDENCE_DIR", tmp_path)

    base = dict(total_outbox=1, total_kafka=1, matched=1,
               missing_in_kafka=[], missing_in_outbox=[],
               mismatched_fields={}, ok=True)
    report1 = {**base, "window_start": "2026-08-17T00:00:00",
              "window_end": "2026-08-17T01:00:00"}
    report2 = {**base, "window_start": "2026-08-17T01:00:00",
              "window_end": "2026-08-17T02:00:00"}

    path1 = shadow._write_evidence_report(report1)
    path2 = shadow._write_evidence_report(report2)

    assert path1 == path2
    content = path1.read_text(encoding="utf-8")
    assert content.count("## ") == 2
    assert "2026-08-17T00:00:00" in content
    assert "2026-08-17T01:00:00" in content
