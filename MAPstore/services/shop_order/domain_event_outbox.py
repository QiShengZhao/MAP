"""Reliable publisher for the ORDER-owned domain-event outbox."""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta

from sqlalchemy import select, update

from thor_platform.config import settings
from thor.data.eventbus import bus
from thor.data.eventbus.avro_serde import avro_encode
from thor.data.eventbus.kafka_client import KafkaProducerHolder
from thor.data.eventbus.schemas import DOMAIN_EVENT_V1
from thor_platform import db as db_mod
from MAPstore.core.db_bindings import ORDER
from thor_platform.redis_client import redis_client
from MAPstore.backend.domain.order_event_models import OrderDomainEvent

log = logging.getLogger("shop_order.domain_outbox")
DEAD = "dead"


def _now() -> datetime:
    return datetime.utcnow()


def build_envelope(event: OrderDomainEvent) -> dict:
    return {
        "id": event.id,
        "tenant_id": event.tenant_id,
        "type": event.event_type,
        "schema_version": 1,
        "ts": event.created_at.isoformat() if event.created_at else "",
        "trace_id": event.trace_id or "",
        "aggregate_type": event.aggregate_type,
        "aggregate_id": event.aggregate_id,
        "payload": event.payload or {},
    }


async def _publish_redis(event: OrderDomainEvent) -> None:
    """Publish a canonical value DTO; no consumer-service implementation import."""
    envelope = build_envelope(event)
    data = json.dumps(envelope, ensure_ascii=False, default=str)
    await redis_client.publish(f"domain-events:{event.tenant_id}", data)


async def _publish_kafka(event: OrderDomainEvent) -> None:
    record = bus.build_domain_event(build_envelope(event))
    value = await avro_encode("domain-events-value", record,
                              schema=DOMAIN_EVENT_V1)
    producer = await KafkaProducerHolder.get()
    await producer.send_and_wait(
        settings.KAFKA_TOPIC_DOMAIN_EVENTS,
        value=value,
        key=event.tenant_id.encode(),
        headers=[("content-type", b"avro"),
                 ("event-id", record["event_id"].encode())],
    )


async def publish_pending_events(limit: int = 100) -> int:
    """Lease, publish and checkpoint ORDER events with retry/backoff/dead state."""
    published = 0
    async with db_mod.session_for(ORDER) as db:
        now = _now()
        # A crashed worker must not strand an event in processing forever.
        await db.execute(update(OrderDomainEvent).where(
            OrderDomainEvent.status == "processing",
            OrderDomainEvent.locked_at < now - timedelta(minutes=5),
        ).values(status="pending", locked_at=None, available_at=now))
        rows = (await db.scalars(select(OrderDomainEvent).where(
            OrderDomainEvent.status.in_(["pending", "failed"]),
            OrderDomainEvent.available_at <= now,
            OrderDomainEvent.attempts < OrderDomainEvent.max_attempts,
        ).with_for_update(skip_locked=True)
          .order_by(OrderDomainEvent.created_at).limit(limit))).all()
        for event in rows:
            event.status = "processing"
            event.attempts += 1
            event.locked_at = now
            try:
                # Redis is the local/default shared bus.  Kafka mode uses the
                # same canonical DOMAIN_EVENT_V1 contract.
                if settings.EVENT_BUS == "kafka":
                    await _publish_kafka(event)
                else:
                    await _publish_redis(event)
                event.status = "published"
                event.published_at = _now()
                event.locked_at = None
                event.last_error = ""
                published += 1
            except Exception as exc:  # noqa: BLE001
                event.last_error = str(exc)[:2000]
                event.locked_at = None
                if event.attempts >= event.max_attempts:
                    event.status = DEAD
                    log.error("ORDER domain event DEAD id=%s: %s", event.id, exc)
                else:
                    event.status = "failed"
                    event.available_at = _now() + timedelta(
                        seconds=min(3600, 2 ** min(event.attempts, 10)))
                    log.warning("ORDER domain event retry id=%s: %s", event.id,
                                exc)
        await db.commit()
    return published


async def domain_event_loop(interval: float = 2.0) -> None:
    import asyncio

    while True:
        try:
            await publish_pending_events()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("ORDER domain event worker tick failed")
        await asyncio.sleep(interval)
