"""统一发布入口。灰度：EVENT_SERIALIZATION=avro|json；EVENT_BUS=kafka|redis。"""
import json
import logging
import time
import uuid
from typing import Any

from map_platform.config import settings
from agent.data.eventbus.kafka_client import KafkaProducerHolder
from agent.data.eventbus.avro_serde import avro_encode
from agent.data.eventbus.schemas import ENV_VALUES
from map_platform.redis_client import get_redis

log = logging.getLogger("eventbus.bus")

# payload→v3 顶层列提升的事件类型白名单（窄范围，见 build_run_event 内注释）。
_PAYLOAD_PROMOTED_TYPES = {"model.call"}


def build_run_event(*, run_id: str, tenant_id: str, seq: int, event_type: str,
                    payload: dict[str, Any], workspace_id: str | None = None,
                    agent_name: str | None = None, cost_usd: float | None = None,
                    trace_id: str | None = None, env: str | None = None,
                    agent_version: str | None = None,
                    playbook_version: str | None = None,
                    prompt_version: str | None = None,
                    workflow_version: str | None = None,
                    tool_version: str | None = None,
                    tokens_in: int | None = None, tokens_out: int | None = None,
                    latency_ms: int | None = None) -> dict:
    """v3 字段（3A0-3）只在 EVENT_SCHEMA_V3_ENABLED=true 时写进返回的 dict——
    flag 关闭时必须与升级前逐字节一致，下游未预期这些 key 的旧消费者才不会被
    动到。调用方尚未接线的版本参数（3A5-1 前）一律留 None，这里兜底成
    schema 约定的默认值，不因为漏填而报错。"""
    event = {
        "event_id": str(uuid.uuid4()),
        "run_id": run_id, "tenant_id": tenant_id, "seq": seq,
        "event_type": event_type, "ts_ms": int(time.time() * 1000),
        "payload": json.dumps(payload, ensure_ascii=False, default=str),
        "workspace_id": workspace_id, "agent_name": agent_name,
        "cost_usd": cost_usd, "trace_id": trace_id,
    }
    if not settings.EVENT_SCHEMA_V3_ENABLED:
        return event

    resolved_env = env if env is not None else "prod"
    if resolved_env not in ENV_VALUES:
        # Failure Case（batch3A-plan §2.3）：未知 env 值 fail-loud，不许静默
        # 混进 Doris 的分区键。
        raise ValueError(
            f"build_run_event: unknown env {resolved_env!r}, "
            f"must be one of {sorted(ENV_VALUES)}")

    event.update({
        "env": resolved_env,
        "agent_version": agent_version or "",
        "playbook_version": playbook_version or "",
        "prompt_version": prompt_version or "",
        "workflow_version": workflow_version or "",
        "tool_version": tool_version or "",
        "tokens_in": tokens_in if tokens_in is not None else 0,
        "tokens_out": tokens_out if tokens_out is not None else 0,
        "latency_ms": latency_ms if latency_ms is not None else 0,
    })
    # v3 语义的 cost_usd 默认是 0（非 null）；字段本身仍是 v2 的 nullable
    # double（原因见 schemas.py 顶部注释），调用方显式传 None/未传时在这里
    # 兜成 0.0，而不是让它继续裸露成 None。显式传了值就尊重调用方。
    if event["cost_usd"] is None:
        event["cost_usd"] = 0.0

    if event_type in _PAYLOAD_PROMOTED_TYPES:
        # H1 意图守护（3A5 验收裁定，2026-08-17）：Runner.emit 的调用约定被
        # 全仓测试桩钉死为 3 参数，成本四元组只能随 payload 走——在契约层把
        # model.call 的 payload 数值提升到 v3 顶层列，3A2 的 fact_model_calls
        # 摄取才不必解析 payload JSON。仅在调用方未显式传参时提升（显式优先）。
        if tokens_in is None:
            event["tokens_in"] = int(payload.get("tokens_in") or 0)
        if tokens_out is None:
            event["tokens_out"] = int(payload.get("tokens_out") or 0)
        if latency_ms is None:
            event["latency_ms"] = int(payload.get("latency_ms") or 0)
        if cost_usd is None:
            event["cost_usd"] = float(payload.get("cost_usd") or 0.0)
    return event


def build_domain_event(envelope: dict, *, env: str | None = None) -> dict:
    """把 outbox ``build_envelope()``（MAPstore/services/shop_erp/events.py）产出的信封
    转成 DOMAIN_EVENT_V1 的 Avro record：字段改名（id→event_id，type→
    event_type，ts→occurred_at）+ payload 序列化为 JSON string。event_id 是
    下游（audit 幂等/Doris 去重/结算消费）唯一能依赖的事件级唯一键——聚合维
    度组合键在同聚合同秒多事件时会撞，撑不住去重语义，因此必填、不兜底成
    空串。只做数据整形，不发布——接发布链路是 3A1-2 的范围。"""
    resolved_env = env if env is not None else "prod"
    if resolved_env not in ENV_VALUES:
        raise ValueError(
            f"build_domain_event: unknown env {resolved_env!r}, "
            f"must be one of {sorted(ENV_VALUES)}")
    event_id = envelope.get("id")
    if not event_id:
        raise ValueError("build_domain_event: envelope missing 'id' "
                         "(outbox row id) — event_id is a required field")
    payload = envelope.get("payload")
    if not isinstance(payload, str):
        payload = json.dumps(payload, ensure_ascii=False, default=str)
    return {
        "event_id": str(event_id),
        "schema_version": envelope.get("schema_version", 1),
        "trace_id": envelope.get("trace_id") or "",
        "aggregate_type": envelope.get("aggregate_type") or "",
        "aggregate_id": envelope.get("aggregate_id") or "",
        "tenant_id": envelope.get("tenant_id") or "",
        "event_type": envelope.get("type") or "",
        "occurred_at": envelope.get("ts") or "",
        "payload": payload,
        "env": resolved_env,
    }


def _legacy_event_dict(event: dict) -> dict:
    """与现有 SSE/WS 通道兼容的格式。"""
    payload = event.get("payload")
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            payload = {"raw": payload}
    return {"seq": event["seq"], "type": event["event_type"], "payload": payload}


async def _publish_redis(event: dict) -> None:
    r = await get_redis()
    legacy = _legacy_event_dict(event)
    data = json.dumps(legacy, ensure_ascii=False)
    await r.xadd(f"run:{event['run_id']}:events",
                 {"data": json.dumps(event, ensure_ascii=False)},
                 maxlen=10000, approximate=True)
    channel = f"tenant:{event['tenant_id']}:run:{event['run_id']}:events"
    await r.publish(channel, data)
    await r.publish(f"run:{event['run_id']}:notify", str(event["seq"]))


async def publish_run_event(event: dict) -> None:
    if settings.EVENT_BUS == "redis":
        await _publish_redis(event)
        return

    producer = await KafkaProducerHolder.get()
    if settings.EVENT_SERIALIZATION == "avro":
        # subject 不变（run-events-value）；flag 只决定序列化时用哪版 schema
        # ——BACKWARD 演进模型下同一 subject 可以有多个已注册版本。flag 关
        # 时不传 schema，avro_encode 落回 SUBJECTS 里注册的 v2，与升级前
        # 完全一致。
        schema = None
        if settings.EVENT_SCHEMA_V3_ENABLED:
            from agent.data.eventbus.schemas import RUN_EVENT_V3
            schema = RUN_EVENT_V3
        value = await avro_encode("run-events-value", event, schema=schema)
        content_type = b"avro"
    else:
        value = json.dumps(event, ensure_ascii=False).encode()
        content_type = b"json"
    await producer.send_and_wait(
        settings.KAFKA_TOPIC_RUN_EVENTS,
        value=value,
        key=event["tenant_id"].encode(),
        headers=[("content-type", content_type),
                 ("event-id", event["event_id"].encode())],
    )


async def decode_value(value: bytes, headers: list[tuple[str, bytes]] | None) -> dict:
    hdr = dict(headers or {})
    ct = hdr.get("content-type", b"json")
    if ct == b"avro":
        from agent.data.eventbus.avro_serde import avro_decode
        return await avro_decode(value)
    return json.loads(value)
