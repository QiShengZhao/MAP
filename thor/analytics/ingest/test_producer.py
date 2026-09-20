"""3A2-3 端到端验证用的测试事件生产者——**不是生产代码**，是本任务
「起 kafka→发几条 v3 事件→routine load 进 fact 表→SELECT 计数对上」这条
验证链路的驱动脚本，留在仓库里方便下次重验（比如升级 Doris 版本后回归）。

两类事件：
1. run-events：直接发到 ``run-events-json``（event-relay 在
   ``RELAY_MIRROR_JSON=true`` 时会把 run-events 镜像成的 topic），JSON
   格式，字段对齐 ``eventbus.bus.build_run_event`` 在 v3 flag 开启时的
   输出形状——本脚本不跑 event-relay（它依赖完整 .env 和额外容器构建），
   直接模拟"event-relay 镜像出来之后"的样子，验证的是 routine load 消费
   run-events-json → Doris 落表这一段（run-events(Avro)→event-relay→
   run-events-json 那一跳是 3A0-3/3A1 的既有测试覆盖范围，不重复验证）。
2. domain-events：复用 ``app.eventbus.avro_serde.avro_encode`` +
   ``app.eventbus.schemas.DOMAIN_EVENT_V1``（只读引用，不修改 eventbus/），
   生成与生产环境完全一致的 Confluent wire format Avro 消息，直接发到
   ``domain-events`` 原始 topic——这一段是全链路真实验证（Doris routine
   load 用同一个 Confluent Schema Registry 消费同一个 topic）。

env 统一用 "sim"：这批是合成验证流量，不是真实 prod 事件，混进 prod
分区会污染统计口径——env 隔离是这仓库反复强调的红线，验证脚本自己也要
遵守。

用法::

    .venv-test/Scripts/python.exe backend/analytics/ingest/test_producer.py \\
        --run-events 5 --domain-events 3
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
import uuid
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

KAFKA_BOOTSTRAP_HOST = "127.0.0.1:19092"  # 宿主发布端口，见 ADR-02 端口表
TEST_TENANT_ID = "3a2-verify-tenant"


async def produce_run_events(n_runs: int) -> dict:
    """每个 run 发 5 条事件：model.call(成功) / tool.call / tool.result /
    model.call(带 error，验证失败率信号) / run.completed。返回各 event_type
    计数，供调用方跟 Doris 侧 SELECT 计数比对。"""
    from aiokafka import AIOKafkaProducer

    producer = AIOKafkaProducer(bootstrap_servers=KAFKA_BOOTSTRAP_HOST)
    await producer.start()
    counts: dict[str, int] = {}
    try:
        for i in range(n_runs):
            run_id = str(uuid.uuid4())
            base = dict(
                run_id=run_id, tenant_id=TEST_TENANT_ID, env="sim",
                agent_name="verify-agent", agent_version="v1",
                playbook_version="v1", prompt_version="v1",
                workflow_version="v1", tool_version="v1",
            )
            events = [
                {**base, "event_id": str(uuid.uuid4()), "seq": 1,
                 "event_type": "model.call", "ts_ms": int(time.time() * 1000),
                 "tokens_in": 120, "tokens_out": 45, "cost_usd": 0.0034,
                 "latency_ms": 850,
                 "payload": json.dumps({"model": "gpt-4o-verify"})},
                {**base, "event_id": str(uuid.uuid4()), "seq": 2,
                 "event_type": "tool.call", "ts_ms": int(time.time() * 1000),
                 "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0,
                 "latency_ms": 120,
                 "payload": json.dumps({"tool_name": "verify_tool"})},
                {**base, "event_id": str(uuid.uuid4()), "seq": 3,
                 "event_type": "tool.result", "ts_ms": int(time.time() * 1000),
                 "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0,
                 "latency_ms": 15,
                 "payload": json.dumps({"tool_name": "verify_tool"})},
                {**base, "event_id": str(uuid.uuid4()), "seq": 4,
                 "event_type": "model.call", "ts_ms": int(time.time() * 1000),
                 "tokens_in": 80, "tokens_out": 0, "cost_usd": 0.001,
                 "latency_ms": 200,
                 "payload": json.dumps({"model": "gpt-4o-verify",
                                       "error": "synthetic failure for "
                                                "verification"})},
                {**base, "event_id": str(uuid.uuid4()), "seq": 5,
                 "event_type": "run.completed",
                 "ts_ms": int(time.time() * 1000),
                 "tokens_in": 200, "tokens_out": 45, "cost_usd": 0.0044,
                 "latency_ms": 1200, "payload": json.dumps({})},
            ]
            for ev in events:
                await producer.send_and_wait(
                    "run-events-json",
                    value=json.dumps(ev, ensure_ascii=False).encode(),
                    key=TEST_TENANT_ID.encode())
                counts[ev["event_type"]] = counts.get(ev["event_type"], 0) + 1
    finally:
        await producer.stop()
    return counts


async def produce_domain_events(n: int) -> dict:
    """复用真实 Avro 序列化路径（app.eventbus.avro_serde/schemas，只读
    引用不改动）。"""
    from aiokafka import AIOKafkaProducer

    from thor.data.eventbus.avro_serde import avro_encode
    from thor.data.eventbus.schemas import DOMAIN_EVENT_V1

    producer = AIOKafkaProducer(bootstrap_servers=KAFKA_BOOTSTRAP_HOST)
    await producer.start()
    counts: dict[str, int] = {}
    aggregate_types = ["order", "inventory", "customer"]
    try:
        for i in range(n):
            agg = aggregate_types[i % len(aggregate_types)]
            event = {
                "event_id": str(uuid.uuid4()),
                "schema_version": 1,
                "trace_id": str(uuid.uuid4()),
                "aggregate_type": agg,
                "aggregate_id": str(uuid.uuid4()),
                "tenant_id": TEST_TENANT_ID,
                "event_type": f"{agg}.verify_event",
                "occurred_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
                "payload": json.dumps({"note": "3a2-3 verify"}),
                "env": "sim",
            }
            value = await avro_encode("domain-events-value", event,
                                      schema=DOMAIN_EVENT_V1)
            await producer.send_and_wait(
                "domain-events", value=value, key=TEST_TENANT_ID.encode())
            counts[event["event_type"]] = counts.get(event["event_type"], 0) + 1
    finally:
        await producer.stop()
    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-events", type=int, default=0,
                        help="发几个 run（每个 5 条事件）到 run-events-json")
    parser.add_argument("--domain-events", type=int, default=0,
                        help="发几条 domain-events（Avro）")
    args = parser.parse_args()

    if args.run_events:
        counts = asyncio.run(produce_run_events(args.run_events))
        print(f"[test_producer] run-events-json: {counts} "
              f"(tenant={TEST_TENANT_ID})")
    if args.domain_events:
        counts = asyncio.run(produce_domain_events(args.domain_events))
        print(f"[test_producer] domain-events: {counts} "
              f"(tenant={TEST_TENANT_ID})")


if __name__ == "__main__":
    main()
