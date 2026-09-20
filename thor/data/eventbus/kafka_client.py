"""幂等 Kafka Producer + Topic 管理（aiokafka）"""
import asyncio
import logging
import ssl

from aiokafka import AIOKafkaProducer
from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from aiokafka.errors import TopicAlreadyExistsError

from thor_platform.config import settings

log = logging.getLogger("eventbus.kafka")

TOPICS = {
    "run-events": dict(partitions=12, rf=settings.KAFKA_RF, config={
        "retention.ms": str(7 * 24 * 3600 * 1000),
        "cleanup.policy": "delete",
        "min.insync.replicas": str(min(2, settings.KAFKA_RF)),
    }),
    "run-events.dlq": dict(partitions=3, rf=settings.KAFKA_RF, config={
        "retention.ms": str(30 * 24 * 3600 * 1000),
    }),
    "risk-metrics": dict(partitions=6, rf=settings.KAFKA_RF, config={
        "retention.ms": str(24 * 3600 * 1000),
    }),
    "run-events-json": dict(partitions=6, rf=settings.KAFKA_RF, config={
        "retention.ms": str(3600 * 1000),
    }),
    # 三期 3A1-1：ERP 领域事件（DOMAIN_EVENT_V1）的 Kafka 落点。12 分区对齐
    # run-events 的既有规模；30d 保留给下游批同步/对账留出补采窗口（比
    # run-events 的 7d 更长——领域事件是业务事实，补采代价比运行时事件更
    # 高）。生产者侧按 tenant_id 做消息 key（见
    # MAPstore/services/shop_erp/events.py 的 Kafka sink），本 dict 只声明 topic
    # 级配置，不含分区键——分区键是生产者调用 send_and_wait(key=...) 时
    # 决定的。
    "domain-events": dict(partitions=12, rf=settings.KAFKA_RF, config={
        "retention.ms": str(30 * 24 * 3600 * 1000),
        "cleanup.policy": "delete",
        "min.insync.replicas": str(min(2, settings.KAFKA_RF)),
    }),
}


def _security_kwargs() -> dict:
    if settings.KAFKA_SECURITY_PROTOCOL == "PLAINTEXT":
        return {}
    ctx = ssl.create_default_context()
    if settings.KAFKA_SSL_CAFILE:
        ctx.load_verify_locations(settings.KAFKA_SSL_CAFILE)
    kw: dict = {"security_protocol": settings.KAFKA_SECURITY_PROTOCOL, "ssl_context": ctx}
    if settings.KAFKA_SECURITY_PROTOCOL.startswith("SASL"):
        kw.update(
            sasl_mechanism=settings.KAFKA_SASL_MECHANISM,
            sasl_plain_username=settings.KAFKA_SASL_USERNAME,
            sasl_plain_password=settings.KAFKA_SASL_PASSWORD,
        )
    return kw


async def ensure_topics() -> None:
    admin = AIOKafkaAdminClient(bootstrap_servers=settings.KAFKA_BOOTSTRAP, **_security_kwargs())
    await admin.start()
    try:
        for name, c in TOPICS.items():
            topic = NewTopic(name, num_partitions=c["partitions"], replication_factor=c["rf"],
                             topic_configs=c.get("config", {}))
            try:
                await admin.create_topics([topic])
                log.info("topic created: %s", name)
            except TopicAlreadyExistsError:
                pass
    finally:
        await admin.close()


class KafkaProducerHolder:
    _producer: AIOKafkaProducer | None = None
    _lock = asyncio.Lock()

    @classmethod
    async def get(cls) -> AIOKafkaProducer:
        if cls._producer is None:
            async with cls._lock:
                if cls._producer is None:
                    p = AIOKafkaProducer(
                        bootstrap_servers=settings.KAFKA_BOOTSTRAP,
                        enable_idempotence=True,
                        acks="all",
                        linger_ms=5,
                        compression_type="zstd",
                        max_request_size=1024 * 1024,
                        request_timeout_ms=15000,
                        **_security_kwargs(),
                    )
                    await p.start()
                    cls._producer = p
        return cls._producer

    @classmethod
    async def close(cls) -> None:
        if cls._producer:
            await cls._producer.stop()
            cls._producer = None
