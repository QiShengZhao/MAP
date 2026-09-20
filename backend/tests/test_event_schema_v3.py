"""三期 3A0-3：事件 schema v3（H1 契约）。

覆盖四件事：
1. v3 序列化往返；
2. BACKWARD 实证——v2 reader 用 v2 schema 解 v3 producer 写出的字节，不炸、
   拿到的仍是完整的 v2 视图（旧消费者不必重启也不必改代码）；
3. 缺省值/env 枚举校验/DOMAIN_EVENT_V1 往返与信封字段对齐；
4. EVENT_SCHEMA_V3_ENABLED=false 时，build_run_event()/publish_run_event()
   产出与升级前逐字节等价——这是灰度开关最基本的安全网。
"""
import io
import json
import struct
import uuid

import fastavro
import pytest

from thor_platform.config import settings
from thor.data.eventbus import avro_serde, bus
from thor.data.eventbus.schemas import DOMAIN_EVENT_V1, ENV_VALUES, RUN_EVENT_V2, RUN_EVENT_V3

pytestmark = pytest.mark.asyncio


# ------------------------------------------------------------ fixtures
class _FakeRegistry:
    """按 schema 对象身份分配递增 id——同一进程内可同时服务 v2/v3/domain
    三种 schema，模拟真实 Schema Registry 对同一 subject 多版本共存的行为。
    """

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
    monkeypatch.setattr(avro_serde, "registry", lambda: reg)
    return reg


def _v3_fields(**over):
    base = dict(
        event_id="e1", run_id="r1", tenant_id="t1", seq=1,
        event_type="tool.call", ts_ms=1_700_000_000_000, payload="{}",
        workspace_id=None, agent_name="main", cost_usd=0.02, trace_id=None,
        env="prod", agent_version="a-1", playbook_version="p-1",
        prompt_version="pr-1", workflow_version="w-1", tool_version="tv-1",
        tokens_in=120, tokens_out=45, latency_ms=830,
    )
    base.update(over)
    return base


# ------------------------------------------------------------ 1. v3 序列化往返
async def test_v3_roundtrip_wire_format(fake_registry):
    record = _v3_fields()
    data = await avro_serde.avro_encode("run-events-value", record, schema=RUN_EVENT_V3)
    assert data[0:1] == b"\x00"
    sid = struct.unpack(">I", data[1:5])[0]
    assert sid in fake_registry._parsed

    out = await avro_serde.avro_decode(data)
    assert out["env"] == "prod"
    assert out["agent_version"] == "a-1"
    assert out["tool_version"] == "tv-1"
    assert out["tokens_in"] == 120
    assert out["tokens_out"] == 45
    assert out["latency_ms"] == 830
    # v3 复用 v2 的 cost_usd 字段（不重复声明同名字段，见 schemas.py 顶部
    # 演进注释——重复声明会在 dict 往返时静默丢值，已用 fastavro 实测过）。
    assert out["cost_usd"] == 0.02


# ------------------------------------------------------------ 2. BACKWARD 实证
def test_v2_reader_reads_v3_data():
    """v2 消费者拿着 v2 schema 去解 v3 producer 写出的字节：不报错，v2 视野
    内的字段值完整；v3 才有的字段消费者本来就不知道，读不出属预期。"""
    v3_record = _v3_fields(agent_name="worker-7", cost_usd=1.23)
    writer_schema = fastavro.parse_schema(RUN_EVENT_V3)
    reader_schema = fastavro.parse_schema(RUN_EVENT_V2)

    buf = io.BytesIO()
    fastavro.schemaless_writer(buf, writer_schema, v3_record)
    buf.seek(0)

    out = fastavro.schemaless_reader(buf, writer_schema, reader_schema=reader_schema)

    # v2 视野内的字段（含 v1→v2 时追加的 workspace_id/agent_name/cost_usd/
    # trace_id）必须完整无损。
    for key in (f["name"] for f in RUN_EVENT_V2["fields"]):
        assert key in out
    assert out["agent_name"] == "worker-7"
    assert out["cost_usd"] == 1.23
    assert out["event_type"] == "tool.call"
    # v3 独有字段不在 v2 reader 的输出形状里——旧消费者的代码不会因为多出的
    # key 而需要改一行。
    for key in ("env", "agent_version", "tool_version", "tokens_in",
                "tokens_out", "latency_ms"):
        assert key not in out


# ------------------------------------------------------------ 3a. 缺省值断言
async def test_build_run_event_v3_defaults_when_flag_on(monkeypatch):
    monkeypatch.setattr(settings, "EVENT_SCHEMA_V3_ENABLED", True)
    event = bus.build_run_event(
        run_id="r2", tenant_id="t2", seq=1, event_type="model.call",
        payload={"x": 1})
    assert event["env"] == "prod"
    assert event["agent_version"] == ""
    assert event["playbook_version"] == ""
    assert event["prompt_version"] == ""
    assert event["workflow_version"] == ""
    assert event["tool_version"] == ""
    assert event["tokens_in"] == 0
    assert event["tokens_out"] == 0
    assert event["latency_ms"] == 0
    # cost_usd 未传时在 v3 语义下落 0（不是 None）——见 schemas.py 顶部注释
    # 对该字段复用决策的说明。
    assert event["cost_usd"] == 0.0


async def test_build_run_event_v3_respects_explicit_values(monkeypatch):
    monkeypatch.setattr(settings, "EVENT_SCHEMA_V3_ENABLED", True)
    event = bus.build_run_event(
        run_id="r3", tenant_id="t3", seq=1, event_type="model.call",
        payload={}, env="sim", agent_version="agent-9",
        tokens_in=10, tokens_out=20, latency_ms=99, cost_usd=0.5)
    assert event["env"] == "sim"
    assert event["agent_version"] == "agent-9"
    assert event["tokens_in"] == 10
    assert event["tokens_out"] == 20
    assert event["latency_ms"] == 99
    assert event["cost_usd"] == 0.5


async def test_model_call_payload_promotes_to_v3_columns(monkeypatch):
    """3A5 验收裁定：Runner.emit 签名被测试桩钉死，model.call 的成本四元组
    只能随 payload 走——build_run_event 在契约层把它们提升到 v3 顶层列
    （仅 model.call；显式参数优先；其他事件类型不提升）。"""
    monkeypatch.setattr(settings, "EVENT_SCHEMA_V3_ENABLED", True)
    payload = {"model": "m", "tokens_in": 180, "tokens_out": 50,
               "cost_usd": 0.03, "latency_ms": 420}
    event = bus.build_run_event(
        run_id="r5", tenant_id="t5", seq=1, event_type="model.call",
        payload=payload)
    assert (event["tokens_in"], event["tokens_out"]) == (180, 50)
    assert event["cost_usd"] == 0.03
    assert event["latency_ms"] == 420

    # 显式参数优先于 payload
    event2 = bus.build_run_event(
        run_id="r5", tenant_id="t5", seq=2, event_type="model.call",
        payload=payload, tokens_in=1)
    assert event2["tokens_in"] == 1
    assert event2["tokens_out"] == 50  # 未显式传的仍提升

    # 非白名单事件类型不提升
    event3 = bus.build_run_event(
        run_id="r5", tenant_id="t5", seq=3, event_type="tool.call",
        payload=payload)
    assert event3["tokens_in"] == 0 and event3["cost_usd"] == 0.0


async def test_build_run_event_unknown_env_fails_loud(monkeypatch):
    """Failure Case（batch3A-plan §2.3）：未知 env 值必须 fail-loud，不能悄悄
    混进 Doris 的分区键。"""
    monkeypatch.setattr(settings, "EVENT_SCHEMA_V3_ENABLED", True)
    with pytest.raises(ValueError, match="env"):
        bus.build_run_event(run_id="r4", tenant_id="t4", seq=1,
                            event_type="model.call", payload={}, env="staging")
    assert "staging" not in ENV_VALUES  # 前提断言：确实是非法值


# ------------------------------------------------------------ 3b. DOMAIN_EVENT_V1
def _fake_outbox_event(**over):
    from datetime import datetime

    class E:
        id = "oe-1"
        tenant_id = "t-dom"
        event_type = "order.shipped"
        aggregate_type = "order"
        aggregate_id = "o-1"
        payload = {"order_no": "SHOP-1", "qty": 2}
        trace_id = "req-dom-1"
        created_at = datetime(2026, 8, 17, 9, 0, 0)

    e = E()
    for k, v in over.items():
        setattr(e, k, v)
    return e


def test_build_domain_event_aligns_with_outbox_envelope():
    """字段对齐 MAPstore/services/shop_erp/events.py::build_envelope() 的信封——这是
    交付要求里明确写的对齐断言，不是顺带验证。"""
    from MAPstore.services.shop_erp.events import SCHEMA_VERSION, build_envelope

    envelope = build_envelope(_fake_outbox_event())
    record = bus.build_domain_event(envelope)

    assert record["event_id"] == envelope["id"]           # id → event_id
    assert record["schema_version"] == SCHEMA_VERSION
    assert record["trace_id"] == envelope["trace_id"]
    assert record["aggregate_type"] == envelope["aggregate_type"]
    assert record["aggregate_id"] == envelope["aggregate_id"]
    assert record["tenant_id"] == envelope["tenant_id"]
    assert record["event_type"] == envelope["type"]      # type → event_type
    assert record["occurred_at"] == envelope["ts"]        # ts → occurred_at
    assert json.loads(record["payload"]) == envelope["payload"]
    assert record["env"] == "prod"                        # 默认


async def test_domain_event_v1_roundtrip(fake_registry):
    from MAPstore.services.shop_erp.events import build_envelope

    envelope = build_envelope(_fake_outbox_event())
    record = bus.build_domain_event(envelope, env="sim")
    assert record["env"] == "sim"
    assert record["event_id"] == "oe-1"

    data = await avro_serde.avro_encode("domain-events-value", record,
                                        schema=DOMAIN_EVENT_V1)
    out = await avro_serde.avro_decode(data)
    assert out["event_id"] == "oe-1"
    assert out["event_type"] == "order.shipped"
    assert out["aggregate_id"] == "o-1"
    assert out["env"] == "sim"
    assert json.loads(out["payload"]) == {"order_no": "SHOP-1", "qty": 2}


def test_build_domain_event_missing_id_fails_loud():
    """event_id 是下游去重唯一能依赖的键（audit 幂等/Doris 去重/结算消
    费）——聚合维度组合键在同聚合同秒多事件时会撞，撑不住去重语义，所以
    必填，缺失时 fail-loud 而不是兜底成空串。"""
    envelope = {"tenant_id": "t-x", "type": "order.shipped", "ts": "",
                "trace_id": "", "aggregate_type": "order",
                "aggregate_id": "o-x", "payload": {}}  # 没有 "id"
    with pytest.raises(ValueError, match="event_id"):
        bus.build_domain_event(envelope)


def test_build_domain_event_unknown_env_fails_loud():
    from MAPstore.services.shop_erp.events import build_envelope

    envelope = build_envelope(_fake_outbox_event())
    with pytest.raises(ValueError, match="env"):
        bus.build_domain_event(envelope, env="bogus")


# ------------------------------------------------------------ 4. flag 关 = 现状不变
async def test_build_run_event_flag_off_matches_pre_v3_shape(monkeypatch):
    """默认（flag 关）时 build_run_event 的返回形状必须和升级前完全一样：
    同样 10 个 key，一个不多一个不少，值也逐一对应。"""
    assert settings.EVENT_SCHEMA_V3_ENABLED is False  # 默认值本身没被此改动动过

    fixed_id = uuid.UUID("11111111-1111-1111-1111-111111111111")
    monkeypatch.setattr(bus.uuid, "uuid4", lambda: fixed_id)
    monkeypatch.setattr(bus.time, "time", lambda: 1_700_000_000.0)

    event = bus.build_run_event(
        run_id="r5", tenant_id="t5", seq=3, event_type="tool.call",
        payload={"a": 1}, workspace_id="ws-1", agent_name="main",
        cost_usd=0.07, trace_id="trace-9")

    expected = {
        "event_id": str(fixed_id),
        "run_id": "r5", "tenant_id": "t5", "seq": 3,
        "event_type": "tool.call", "ts_ms": 1_700_000_000_000,
        "payload": json.dumps({"a": 1}, ensure_ascii=False, default=str),
        "workspace_id": "ws-1", "agent_name": "main",
        "cost_usd": 0.07, "trace_id": "trace-9",
    }
    assert event == expected
    assert set(event.keys()) == set(expected.keys())  # 一个 v3 key 都不该出现


async def test_build_run_event_flag_off_ignores_v3_kwargs():
    """flag 关时即便调用方（尚未接线完的过渡态）传了 v3 参数，也必须被完全
    忽略——不应该出现在返回的事件里，也不该触发 env 校验。"""
    event = bus.build_run_event(
        run_id="r6", tenant_id="t6", seq=1, event_type="tool.call",
        payload={}, env="not-a-real-env", tokens_in=999)
    assert "env" not in event
    assert "tokens_in" not in event


async def test_publish_run_event_schema_switches_on_flag(monkeypatch, fake_registry):
    """生产者是否吐出 v3 字段完全由 flag 决定，subject 不变——这是交付条目 3
    要求的『生产者切换 v3 序列化受 flag 控制』的直接证据。"""
    captured = {}

    class FakeProducer:
        async def send_and_wait(self, topic, value, key, headers):
            captured["topic"] = topic
            captured["value"] = value
            captured["headers"] = dict(headers)

    class FakeHolder:
        @classmethod
        async def get(cls):
            return FakeProducer()

    monkeypatch.setattr(bus, "KafkaProducerHolder", FakeHolder)
    monkeypatch.setattr(settings, "EVENT_BUS", "kafka")
    monkeypatch.setattr(settings, "EVENT_SERIALIZATION", "avro")

    # flag 关：走 v2 schema。
    monkeypatch.setattr(settings, "EVENT_SCHEMA_V3_ENABLED", False)
    off_event = bus.build_run_event(run_id="r7", tenant_id="t7", seq=1,
                                    event_type="tool.call", payload={})
    await bus.publish_run_event(off_event)
    decoded_off = await avro_serde.avro_decode(captured["value"])
    assert "env" not in decoded_off

    # flag 开：走 v3 schema，producer 侧字段齐活。
    monkeypatch.setattr(settings, "EVENT_SCHEMA_V3_ENABLED", True)
    on_event = bus.build_run_event(run_id="r7", tenant_id="t7", seq=2,
                                   event_type="tool.call", payload={})
    await bus.publish_run_event(on_event)
    decoded_on = await avro_serde.avro_decode(captured["value"])
    assert decoded_on["env"] == "prod"
    assert decoded_on["tokens_in"] == 0
