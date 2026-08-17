"""3A2-3 ①附：domain-events Avro→JSON 桥接（真实验证过程中发现的必要件，
不是原计划的一部分——记入 ADR-02「domain-events 摄取偏离」）。

**为什么需要这个模块**：Doris routine load 原生只支持 CSV/JSON 两种消息
格式；Avro/Protobuf 需要额外部署「Doris Kafka Connector」（一个独立的
Kafka Connect sink 组件），本次未部署（超出 3A2 单机验证的合理范围）。
实测直接对 ``domain-events``（DOMAIN_EVENT_V1，Confluent wire format Avro）
建 routine load，报 ``confluent.schema.registry.url is invalid property``
——不是配错了参数名，是这个能力在纯 routine load 里根本不存在。

run-events 系事实表能绕开这个问题，是因为它们消费的是
``run-events-json``——event-relay 在 ``RELAY_MIRROR_JSON=true`` 时已经把
run-events 镜像成纯 JSON topic 了（3A0-3/3A1 的既有基础设施）。
domain-events 没有对应的 JSON 镜像通道，造一个需要碰
``eventbus/relay_consumer.py``，本任务边界不许碰 ``eventbus/``。

**这个模块做什么**：在 ``analytics/`` 包内（不碰 eventbus/）实现同款镜像
逻辑——消费 ``domain-events``（Avro），用生产环境同一份解码代码
（``app.eventbus.avro_serde.avro_decode``，只读引用）解出真实 dict，
JSON 序列化后转发到 ``domain-events-json``（新 topic，Kafka 默认开
auto-create，不需要额外建 topic 的步骤）。之后 Doris 侧对
``domain-events-json`` 建 JSON 格式的 routine load，机制与
``rl_fact_agent_runs`` 等完全一致（见 ``routine_load.py``）。

**已知限制（如实记录，不是假装做完）**：本模块只提供 ``run_bridge_once()``
（消费一个有限时间窗口内的消息后返回，供验证脚本调用）和
``bridge_loop()``（持续运行版，供未来接入 scheduler）——**当前未注册进
``app.scheduling.job_modules``**（3A2-3 交付时只挂了
``analytics.ingest.pg_sync`` 一个新 job，遵守任务边界「job_modules.py
追加一行」的字面约束；domain-events 桥接要变成生产常驻链路，需要再追加
一行 import，这是本次验收后的已知后续任务，不是本次假装完成）。
"""
from __future__ import annotations

import asyncio
import json
import logging
import sys
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

log = logging.getLogger("analytics.domain_events_bridge")

KAFKA_BOOTSTRAP_HOST = "127.0.0.1:19092"  # 宿主发布端口；容器内网用 kafka:29092
SOURCE_TOPIC = "domain-events"
BRIDGED_TOPIC = "domain-events-json"


async def run_bridge_once(*, timeout_sec: float = 15.0,
                          bootstrap: str = KAFKA_BOOTSTRAP_HOST) -> int:
    """消费 ``timeout_sec`` 秒内到达的全部 domain-events 消息，解码后转发
    到 ``domain-events-json``。返回转发条数。用于验证脚本——一次性跑一批，
    不是常驻循环（常驻版见 ``bridge_loop``）。"""
    from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

    from app.eventbus.avro_serde import avro_decode

    consumer = AIOKafkaConsumer(
        SOURCE_TOPIC, bootstrap_servers=bootstrap,
        group_id="domain-events-bridge-verify",
        auto_offset_reset="earliest", enable_auto_commit=True)
    producer = AIOKafkaProducer(bootstrap_servers=bootstrap)
    await consumer.start()
    await producer.start()
    n = 0
    try:
        while True:
            batch = await consumer.getmany(timeout_ms=int(timeout_sec * 1000))
            if not batch:
                break
            for _tp, msgs in batch.items():
                for m in msgs:
                    try:
                        decoded = await avro_decode(m.value)
                    except Exception:  # noqa: BLE001
                        log.exception("domain-events bridge decode failed")
                        continue
                    await producer.send_and_wait(
                        BRIDGED_TOPIC,
                        value=json.dumps(decoded, ensure_ascii=False).encode(),
                        key=m.key)
                    n += 1
    finally:
        await consumer.stop()
        await producer.stop()
    return n


async def bridge_loop(bootstrap: str = "kafka:29092") -> None:
    """常驻版（供未来接入 scheduler；当前未注册，见模块 docstring）：持续
    消费 domain-events，逐条解码转发，不设超时退出。"""
    from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

    from app.eventbus.avro_serde import avro_decode

    consumer = AIOKafkaConsumer(
        SOURCE_TOPIC, bootstrap_servers=bootstrap,
        group_id="domain-events-bridge", enable_auto_commit=False,
        auto_offset_reset="latest")
    producer = AIOKafkaProducer(bootstrap_servers=bootstrap)
    await consumer.start()
    await producer.start()
    try:
        while True:
            batch = await consumer.getmany(timeout_ms=500)
            for _tp, msgs in batch.items():
                for m in msgs:
                    try:
                        decoded = await avro_decode(m.value)
                    except Exception:  # noqa: BLE001
                        log.exception("domain-events bridge decode failed")
                        continue
                    await producer.send_and_wait(
                        BRIDGED_TOPIC,
                        value=json.dumps(decoded, ensure_ascii=False).encode(),
                        key=m.key)
            if batch:
                await consumer.commit()
    finally:
        await consumer.stop()
        await producer.stop()


def main() -> None:
    n = asyncio.run(run_bridge_once())
    print(f"[domain_events_bridge] bridged {n} message(s) "
          f"{SOURCE_TOPIC} -> {BRIDGED_TOPIC}")


if __name__ == "__main__":
    main()
