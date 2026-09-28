import asyncio
import json
from pathlib import Path

import yaml

from MAPstore.runtime.domain_events import (
    DOMAIN_EVENT_V1,
    avro_decode,
    avro_encode,
    build_domain_event,
)

ROOT = Path(__file__).resolve().parents[2]


def test_domain_event_mapping_is_owned_by_commerce():
    event = build_domain_event({
        "id": "event-1", "tenant_id": "tenant-1", "type": "order.created",
        "ts": "2026-09-27T00:00:00", "payload": {"order_id": "o-1"},
    })
    assert event == {
        "event_id": "event-1", "schema_version": 1, "trace_id": "",
        "aggregate_type": "", "aggregate_id": "", "tenant_id": "tenant-1",
        "event_type": "order.created", "occurred_at": "2026-09-27T00:00:00",
        "payload": json.dumps({"order_id": "o-1"}), "env": "prod",
    }


def test_domain_event_requires_owner_event_id():
    try:
        build_domain_event({"tenant_id": "tenant-1"})
    except ValueError as error:
        assert "missing 'id'" in str(error)
    else:
        raise AssertionError("domain event without owner id was accepted")


def test_domain_avro_codec_uses_commerce_registry_settings(monkeypatch):
    from MAPstore.runtime import domain_events

    class Registry:
        async def register(self, subject, schema):
            assert subject == "domain-events-value"
            assert schema == DOMAIN_EVENT_V1
            return 23

        async def get_schema(self, schema_id):
            assert schema_id == 23
            return DOMAIN_EVENT_V1

    monkeypatch.setattr(domain_events, "registry", lambda: Registry())
    record = build_domain_event({"id": "e-2", "tenant_id": "t-2"})
    wire = asyncio.run(avro_encode(record))
    assert wire[:5] == b"\x00\x00\x00\x00\x17"
    assert asyncio.run(avro_decode(wire))["event_id"] == "e-2"


def test_commerce_kafka_runtime_owns_its_topic_creation(monkeypatch):
    from MAPstore.core.config import settings
    from MAPstore.runtime import domain_events

    calls = {}

    class Admin:
        def __init__(self, **kwargs):
            calls["connection"] = kwargs

        async def start(self):
            calls["started"] = True

        async def create_topics(self, topics):
            calls["topic"] = topics[0]

        async def close(self):
            calls["closed"] = True

    monkeypatch.setattr(domain_events, "AIOKafkaAdminClient", Admin)
    monkeypatch.setattr(settings, "COMMERCE_KAFKA_BOOTSTRAP", "commerce-kafka:9092")
    monkeypatch.setattr(settings, "COMMERCE_KAFKA_RF", 3)
    asyncio.run(domain_events.ensure_domain_event_topic())
    assert calls["connection"]["bootstrap_servers"] == "commerce-kafka:9092"
    assert calls["topic"].name == "domain-events"
    assert calls["topic"].replication_factor == 3
    assert calls["closed"] is True


def test_commerce_domain_event_runtime_and_image_no_longer_import_thor_eventbus():
    root = ROOT
    for relative in (
        "MAPstore/services/shop_erp/events.py",
        "MAPstore/services/shop_erp/domain_events_shadow.py",
        "MAPstore/services/shop_order/domain_event_outbox.py",
    ):
        source = (root / relative).read_text()
        assert "thor.data.eventbus" not in source
    dockerfile = (root / "MAPstore/services/Dockerfile.microservice").read_text()
    assert "COPY thor/data/eventbus/" not in dockerfile
    assert "ensure_domain_event_topic" in (
        ROOT / "MAPstore/runtime/domain_events.py").read_text()


def test_order_and_erp_deployments_receive_commerce_kafka_settings():
    expected = {
        "COMMERCE_EVENT_BUS", "COMMERCE_KAFKA_ENABLED",
        "COMMERCE_KAFKA_BOOTSTRAP", "COMMERCE_KAFKA_TOPIC_DOMAIN_EVENTS",
        "COMMERCE_KAFKA_SECURITY_PROTOCOL", "COMMERCE_SCHEMA_REGISTRY_URL",
    }
    for filename in ("docker-compose.yml", "docker-compose.shop.yml"):
        services = yaml.safe_load((ROOT / filename).read_text())["services"]
        for service in ("shop-order", "shop-erp"):
            assert expected <= services[service]["environment"].keys()
    deployments = {
        doc["metadata"]["name"]: doc
        for doc in yaml.safe_load_all(
            (ROOT / "MAPstore/deploy/k8s-shop.yaml").read_text())
        if isinstance(doc, dict) and doc.get("kind") == "Deployment"
    }
    for service in ("shop-order", "shop-erp"):
        env = deployments[service]["spec"]["template"]["spec"][
            "containers"][0]["env"]
        assert expected <= {entry["name"] for entry in env}
