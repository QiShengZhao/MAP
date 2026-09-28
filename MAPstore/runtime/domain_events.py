"""Commerce-owned domain-event contract and Kafka transport.

This module intentionally implements only the Commerce domain-event record; it
does not include Thor Agent Run or risk-metric event schemas.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import ssl
import struct

import fastavro
import httpx
from aiokafka import AIOKafkaProducer
from aiokafka.admin import AIOKafkaAdminClient, NewTopic
from aiokafka.errors import TopicAlreadyExistsError

from MAPstore.core.config import settings

log = logging.getLogger("commerce.domain_events")
_MAGIC = b"\x00"
ENV_VALUES = {"prod", "sim"}

DOMAIN_EVENT_V1 = {
    "type": "record", "name": "DomainEvent", "namespace": "agentplatform.domain",
    "fields": [
        {"name": "event_id", "type": "string"},
        {"name": "schema_version", "type": "int"},
        {"name": "trace_id", "type": "string"},
        {"name": "aggregate_type", "type": "string"},
        {"name": "aggregate_id", "type": "string"},
        {"name": "tenant_id", "type": "string"},
        {"name": "event_type", "type": "string"},
        {"name": "occurred_at", "type": "string"},
        {"name": "payload", "type": "string"},
        {"name": "env", "type": "string", "default": "prod"},
    ],
}


def build_domain_event(envelope: dict, *, env: str | None = None) -> dict:
    resolved_env = env if env is not None else "prod"
    if resolved_env not in ENV_VALUES:
        raise ValueError(f"unknown Commerce domain-event env {resolved_env!r}")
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


class SchemaRegistryClient:
    def __init__(self):
        self.url = settings.COMMERCE_SCHEMA_REGISTRY_URL.rstrip("/")
        self._id: int | None = None
        self._schema: dict | None = None
        self._lock = asyncio.Lock()
        auth = None
        if settings.COMMERCE_SCHEMA_REGISTRY_USER:
            auth = (settings.COMMERCE_SCHEMA_REGISTRY_USER,
                    settings.COMMERCE_SCHEMA_REGISTRY_PASSWORD)
        self._http = httpx.AsyncClient(base_url=self.url, auth=auth, timeout=10)

    async def register(self, subject: str, schema: dict) -> int:
        if subject != "domain-events-value" or schema != DOMAIN_EVENT_V1:
            raise ValueError("Commerce registry accepts only DOMAIN_EVENT_V1")
        if self._id is not None:
            return self._id
        async with self._lock:
            if self._id is None:
                response = await self._http.post(
                    f"/subjects/{subject}/versions",
                    json={"schema": json.dumps(schema), "schemaType": "AVRO"})
                response.raise_for_status()
                self._id = response.json()["id"]
                self._schema = fastavro.parse_schema(schema)
        return self._id

    async def get_schema(self, schema_id: int) -> dict:
        if self._id == schema_id and self._schema is not None:
            return self._schema
        response = await self._http.get(f"/schemas/ids/{schema_id}")
        response.raise_for_status()
        schema = fastavro.parse_schema(json.loads(response.json()["schema"]))
        self._id, self._schema = schema_id, schema
        return schema


_registry: SchemaRegistryClient | None = None


def registry() -> SchemaRegistryClient:
    global _registry
    if _registry is None:
        _registry = SchemaRegistryClient()
    return _registry


async def avro_encode(record: dict) -> bytes:
    schema_id = await registry().register("domain-events-value", DOMAIN_EVENT_V1)
    payload = io.BytesIO()
    fastavro.schemaless_writer(
        payload, fastavro.parse_schema(DOMAIN_EVENT_V1), record)
    return _MAGIC + struct.pack(">I", schema_id) + payload.getvalue()


async def avro_decode(data: bytes) -> dict:
    if len(data) < 5 or data[:1] != _MAGIC:
        raise ValueError("not Confluent wire format")
    schema_id = struct.unpack(">I", data[1:5])[0]
    schema = await registry().get_schema(schema_id)
    return fastavro.schemaless_reader(io.BytesIO(data[5:]), schema)


def _security_kwargs() -> dict:
    protocol = settings.COMMERCE_KAFKA_SECURITY_PROTOCOL
    if protocol == "PLAINTEXT":
        return {}
    context = ssl.create_default_context()
    if settings.COMMERCE_KAFKA_SSL_CAFILE:
        context.load_verify_locations(settings.COMMERCE_KAFKA_SSL_CAFILE)
    options = {"security_protocol": protocol, "ssl_context": context}
    if protocol.startswith("SASL"):
        options.update(
            sasl_mechanism=settings.COMMERCE_KAFKA_SASL_MECHANISM,
            sasl_plain_username=settings.COMMERCE_KAFKA_SASL_USERNAME,
            sasl_plain_password=settings.COMMERCE_KAFKA_SASL_PASSWORD)
    return options


async def ensure_domain_event_topic() -> None:
    admin = AIOKafkaAdminClient(
        bootstrap_servers=settings.COMMERCE_KAFKA_BOOTSTRAP,
        **_security_kwargs())
    await admin.start()
    try:
        topic = NewTopic(
            settings.COMMERCE_KAFKA_TOPIC_DOMAIN_EVENTS,
            num_partitions=12,
            replication_factor=settings.COMMERCE_KAFKA_RF,
            topic_configs={
                "retention.ms": str(30 * 24 * 3600 * 1000),
                "cleanup.policy": "delete",
                "min.insync.replicas": str(
                    min(2, settings.COMMERCE_KAFKA_RF)),
            })
        try:
            await admin.create_topics([topic])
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
                    await ensure_domain_event_topic()
                    producer = AIOKafkaProducer(
                        bootstrap_servers=settings.COMMERCE_KAFKA_BOOTSTRAP,
                        enable_idempotence=True, acks="all", linger_ms=5,
                        compression_type="zstd", max_request_size=1024 * 1024,
                        request_timeout_ms=15000, **_security_kwargs())
                    await producer.start()
                    cls._producer = producer
        return cls._producer

    @classmethod
    async def close(cls) -> None:
        if cls._producer is not None:
            await cls._producer.stop()
            cls._producer = None
