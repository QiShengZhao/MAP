from pathlib import Path


# docker-compose.yml 保留在 monorepo 根目录（backend 的上一级）
COMPOSE = Path(__file__).parents[2] / "docker-compose.yml"


def test_core_services_restart_after_process_failure():
    compose = COMPOSE.read_text(encoding="utf-8")

    for service in (
        "api",
        "worker",
        "scheduler",
        "postgres",
        "redis",
        "kafka",
        "event-relay",
        "audit-writer",
        "risk-consumer",
        "flink-jobmanager",
        "flink-taskmanager",
    ):
        assert f"  {service}:" in compose

    assert compose.count("restart: unless-stopped") >= 11


def test_streaming_services_have_bounded_memory():
    compose = COMPOSE.read_text(encoding="utf-8")

    assert "mem_limit: 1g" in compose
    assert 'KAFKA_HEAP_OPTS: "-Xms512M -Xmx512M"' in compose
    assert "taskmanager.memory.process.size: 768m" in compose
    assert "taskmanager.memory.flink.size: 576m" in compose
    assert "taskmanager.memory.managed.size: 64m" in compose
    assert "taskmanager.memory.jvm-metaspace.size: 128m" in compose
    assert "taskmanager.memory.jvm-overhead.min: 64m" in compose


def test_core_dependencies_have_healthchecks():
    compose = COMPOSE.read_text(encoding="utf-8")

    assert compose.count("healthcheck:") >= 6
    assert 'test: ["CMD", "redis-cli", "ping"]' in compose
    assert "minio/health/live" in compose
    assert "kafka-broker-api-versions" in compose
