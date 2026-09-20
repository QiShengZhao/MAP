"""3A2-3 ①附：domain-events Avro→JSON 桥接（真实验证过程中发现的必要件，
不是原计划的一部分——记入 ADR-02「domain-events 摄取偏离」）。3A2-6 把常驻
模式补齐、验证、注册进 background job（batch3A-plan §3.2 TASK 3A2-6）。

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

**两种运行模式**：

1. ``run_bridge_once()``——一次性模式，消费一个有限时间窗口内的消息后返回。
   供验证脚本调用，3A2-3 交付时已用真机验证过（见任务报告）。消费组
   ``domain-events-bridge-verify``，走宿主发布端口默认值。

2. ``bridge_loop()``（3A2-6 补齐并验证）——常驻循环版，接入
   ``app.scheduling.registry`` 作为 background job：独立消费组
   ``GROUP = "domain-events-bridge"``（与上面验证用的组不同，互不干扰，
   也不与 ``event-archiver``/``domain-events-shadow`` 共享位点）、手动
   commit（``_process_batch`` 里"整批全部转发成功才提交"，转发失败异常
   直接冒泡，位点停在上一次成功提交处——同 ``event_archiver`` "先落盘再
   提交"的纪律，只是这里"落盘"目标是 ``BRIDGED_TOPIC`` 而不是对象存储）、
   解码失败的单条消息进 DLQ（不拖累同批其余消息，也不阻塞位点推进）、
   心跳 ``pipeline_health.beat("domain_events_bridge")``。开关
   ``settings.DOMAIN_EVENTS_BRIDGE_ENABLED``（默认 False，见
   ``app/config.py`` lane D 段）——关闭时 ``_run_once`` 入口就短路返回，
   不连接 Kafka，同 ``event_archiver_loop``"关掉就是真关掉"的纪律。生产
   注册（``register()``，由 ``app.scheduling.job_modules`` import 时触发）
   走 ``settings.KAFKA_BOOTSTRAP``（compose 内网 ``kafka:29092``）；本机从
   宿主直接验证时，通过环境变量/monkeypatch 临时改
   ``settings.KAFKA_BOOTSTRAP`` 为宿主发布端口，不改 ``app/config.py``
   默认值。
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
GROUP = "domain-events-bridge"  # 常驻模式独立消费组（3A2-6）——与
# "domain-events-bridge-verify"（一次性验证脚本）、"event-archiver"、
# "domain-events-shadow" 都不共享位点，互不干扰、各自独立重放。
HEARTBEAT_INTERVAL_SEC = 30


async def run_bridge_once(*, timeout_sec: float = 15.0,
                          bootstrap: str = KAFKA_BOOTSTRAP_HOST) -> int:
    """消费 ``timeout_sec`` 秒内到达的全部 domain-events 消息，解码后转发
    到 ``domain-events-json``。返回转发条数。用于验证脚本——一次性跑一批，
    不是常驻循环（常驻版见 ``bridge_loop``）。"""
    from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

    from thor.data.eventbus.avro_serde import avro_decode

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


# ------------------------------------------------------------- 常驻模式（3A2-6）

async def _process_batch(consumer, producer, batch: dict) -> None:
    """处理一次 ``getmany()`` 拿到的一批消息：逐条解码，解码失败的进 DLQ
    （不拖累同批其余消息，也算"已处理"）；解码成功的转发到
    ``BRIDGED_TOPIC``。**只有整批消息都处理完（转发或进 DLQ）才提交位点**
    ——``producer.send_and_wait`` 抛异常会直接从这个函数冒泡出去，调用方
    看到异常就不会走到下面的 ``consumer.commit()``，位点停在上一次成功
    提交处，重启/重连后这批消息会被重新消费（宁可重复转发，不可丢失，
    同 ``event_archiver`` "攒批与提交位点"一节的取舍）。

    抽成独立函数是为了不依赖真实 Kafka 连接就能测试"写失败不提交"这条
    位点语义——测试直接传假的 consumer/producer/batch 进来。
    """
    from thor.data.eventbus.avro_serde import avro_decode
    from thor.data.eventbus.dlq import send_to_dlq

    has_messages = False
    for _tp, msgs in batch.items():
        for m in msgs:
            has_messages = True
            try:
                decoded = await avro_decode(m.value)
            except Exception as e:  # noqa: BLE001
                log.warning("domain-events bridge decode failed, "
                           "routed to DLQ: %s", e)
                await send_to_dlq(m, e, GROUP)
                continue
            await producer.send_and_wait(
                BRIDGED_TOPIC,
                value=json.dumps(decoded, ensure_ascii=False).encode(),
                key=m.key)
    if has_messages:
        await consumer.commit()


async def _run_once() -> None:
    """一次完整的「连接 -> 消费 -> 断开」生命周期（同
    ``event_archiver._run_once`` 的分层：本函数只在异常时整体退出，外层
    ``bridge_loop`` 负责接住、退避、重连）。flag 关闭时立即返回、不连接
    Kafka——"关掉就是真关掉"。"""
    from thor_platform.config import settings
    if not settings.DOMAIN_EVENTS_BRIDGE_ENABLED:
        return

    from aiokafka import AIOKafkaConsumer, AIOKafkaProducer

    from thor.data.eventbus.kafka_client import _security_kwargs
    from thor.platform_services.pipeline_health import beat

    consumer = AIOKafkaConsumer(
        SOURCE_TOPIC, bootstrap_servers=settings.KAFKA_BOOTSTRAP,
        group_id=GROUP, enable_auto_commit=False,
        auto_offset_reset="earliest", **_security_kwargs())
    producer = AIOKafkaProducer(bootstrap_servers=settings.KAFKA_BOOTSTRAP,
                                **_security_kwargs())
    await consumer.start()
    await producer.start()
    log.info("domain-events bridge started group=%s %s -> %s",
             GROUP, SOURCE_TOPIC, BRIDGED_TOPIC)
    # None 哨兵而非 0.0：保证进程刚起来的第一轮就无条件心跳一次，不依赖
    # ``asyncio.get_event_loop().time()`` 的绝对基准值恰好够大——生产环境
    # 这个基准值（单调时钟）几乎总是远大于 HEARTBEAT_INTERVAL_SEC，但显式
    # 哨兵让这条逻辑不必依赖这个假设，也更容易脱离真实事件循环单测。
    last_beat: float | None = None
    try:
        while True:
            now = asyncio.get_event_loop().time()
            if last_beat is None or now - last_beat > HEARTBEAT_INTERVAL_SEC:
                await beat("domain_events_bridge")
                last_beat = now

            batch = await consumer.getmany(timeout_ms=1000)
            await _process_batch(consumer, producer, batch)
    finally:
        await consumer.stop()
        await producer.stop()


async def bridge_loop() -> None:
    """常驻循环：``_run_once`` 内部是一个理论上不返回的无限循环，只有异常
    （Kafka 断连、DLQ 转发失败等）会让它退出——退出后这里接住、记日志、
    退避重连（同 ``event_archiver_loop``）。flag 关闭时 ``_run_once``
    立即返回，本循环原地空转，不建立任何 Kafka 连接。"""
    from thor_platform.config import settings
    while True:
        try:
            await _run_once()
        except Exception:  # noqa: BLE001
            log.exception("domain-events bridge crashed, restarting after "
                          "backoff")
        await asyncio.sleep(5 if settings.DOMAIN_EVENTS_BRIDGE_ENABLED else 30)


def register() -> None:
    """挂进调度注册器（parallel-plan §3-4）。由
    ``app.scheduling.job_modules`` 在 import 时调用一次。"""
    from thor.scheduling import registry

    registry.register(registry.Job(
        name="domain_events_bridge_timer", fn=bridge_loop, kind="background"))


register()


def main() -> None:
    n = asyncio.run(run_bridge_once())
    print(f"[domain_events_bridge] bridged {n} message(s) "
          f"{SOURCE_TOPIC} -> {BRIDGED_TOPIC}")


if __name__ == "__main__":
    main()
