"""Check a running risk aggregation job in an isolated Kafka/Flink cluster.

Run 'python thor/flink/smoke_test.py' on the host with aiokafka and
PyYAML installed, Docker Compose available and FLINK_IMAGE already built.
Override SMOKE_KAFKA_PORT and SMOKE_REST_PORT if 19092 or 18081 is busy.
Pass --minio-image to test S3 checkpoints instead of a local volume.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import math
import os
from pathlib import Path
import subprocess
import time
import urllib.request
from uuid import uuid4

JOB = "risk-metric-aggregation"
SOURCE = "run-events-json"
SINK = "risk-metrics"
MINUTE = 60_000
METRICS = ("tool_call_rate", "error_rate", "cost_per_min", "distinct_tools",
           "sandbox_exec_rate", "approval_denied", "token_rate")


def local_config(minio_image):
    """Reuse real entrypoints without importing business services or secrets."""
    import yaml

    here = Path(__file__).resolve().parent
    thor = yaml.safe_load((here.parents[1] / "docker-compose.thor.yml").read_text())
    config = yaml.safe_load((here / "compose.smoke.yml").read_text())
    if minio_image:
        config["services"]["minio"]["image"] = minio_image
    else:
        del config["services"]["minio"]
    for name in ("flink-jobmanager", "flink-taskmanager", "flink-submit"):
        src, dst = thor["services"][name], config["services"][name]
        for key in ("entrypoint", "command", "mem_limit", "healthcheck"):
            if key in src:
                dst[key] = src[key]
        env = dst["environment"] = dst["environment"].copy()
        if "FLINK_PROPERTIES" in src["environment"]:
            env["FLINK_PROPERTIES"] = src["environment"]["FLINK_PROPERTIES"]
        if minio_image:
            env.update(FLINK_CHECKPOINT_URI="s3://thor-flink-checkpoints/checkpoints/",
                       FLINK_S3_ENDPOINT="http://minio:9000", FLINK_S3_ACCESS_KEY="smoke",
                       FLINK_S3_SECRET_KEY="smoke-test")
    return json.dumps(config)


async def init_topics(bootstrap):
    from aiokafka.admin import AIOKafkaAdminClient, NewTopic
    from aiokafka.errors import KafkaError

    while True:
        admin = AIOKafkaAdminClient(bootstrap_servers=bootstrap, request_timeout_ms=5_000)
        try:
            await admin.start()
            existing = set(await admin.list_topics())
            missing = [NewTopic(t, num_partitions=6, replication_factor=1)
                       for t in (SOURCE, SINK) if t not in existing]
            if missing:
                await admin.create_topics(missing)
            topics = await admin.describe_topics([SOURCE, SINK])
            if (len(topics) == 2 and all(len(t["partitions"]) == 6
                    and all(p["leader"] >= 0 for p in t["partitions"]) for t in topics)):
                # Wait for the fresh broker's offsets topic and group coordinator
                # before the first Flink checkpoint attempts to commit offsets.
                await admin.list_consumer_group_offsets("flink-risk-agg")
                print(f"Kafka ready: {SOURCE}, {SINK} (6 partitions each)", flush=True)
                return
        except (OSError, KafkaError) as exc:
            print(f"Waiting for Kafka: {exc}", flush=True)
        finally:
            await admin.close()
        await asyncio.sleep(2)


def run_local(timeout, minio_image):
    project = "map-flink-smoke-" + uuid4().hex[:12]
    kafka_port = int(os.getenv("SMOKE_KAFKA_PORT", "19092"))
    rest_port = int(os.getenv("SMOKE_REST_PORT", "18081"))
    if not (0 < kafka_port <= 65535 and 0 < rest_port <= 65535 and kafka_port != rest_port):
        raise ValueError("SMOKE_KAFKA_PORT and SMOKE_REST_PORT must be distinct ports in 1..65535")
    config = local_config(minio_image)

    def compose(*cmd, check=True):
        subprocess.run(["docker", "compose", "-p", project, "--env-file", os.devnull, "-f", "-", *cmd],
                       input=config, text=True, check=check, timeout=180,
                       env=dict(os.environ, FLINK_DEPLOYMENT_TARGET="local"))

    print(f"Starting isolated project {project}", flush=True)
    bootstrap = f"127.0.0.1:{kafka_port}"
    try:
        if minio_image:
            compose("up", "-d", "--wait", "--wait-timeout", "60", "minio")
            compose("exec", "-T", "minio", "mc", "mb", "smoke/thor-flink-checkpoints")
        compose("up", "-d", "--wait", "--wait-timeout", "120",
                "kafka", "flink-jobmanager", "flink-taskmanager")
        asyncio.run(asyncio.wait_for(init_topics(bootstrap), 60))
        compose("run", "--rm", "-T", "--no-deps", "flink-submit")
        rest = f"http://127.0.0.1:{rest_port}"
        job, checkpoint = asyncio.run(asyncio.wait_for(smoke(bootstrap, rest), timeout))
        path = f"checkpoints/{job}/chk-{checkpoint}/_metadata"
        if minio_image:
            compose("exec", "-T", "minio", "mc", "stat", f"smoke/thor-flink-checkpoints/{path}")
        else:
            compose("exec", "-T", "flink-jobmanager", "test", "-s", f"/opt/flink/{path}")
        compose("restart", "--timeout", "5", "flink-taskmanager")
        restored, recovered = wait_for_recovery(rest, job, checkpoint, timeout)
        print(f"PASS {JOB} job={job} restored={restored} new_checkpoint={recovered} "
              f"storage={'s3' if minio_image else 'file'}", flush=True)
    except Exception:
        compose("logs", "--tail=60", check=False)
        raise
    finally:
        # This per-run project only owns the fresh test broker and checkpoint volume.
        compose("down", "--volumes", "--timeout", "10")


def fixture(prefix: str, start: int):
    """Use independent expected values, including events on both sides of a boundary."""
    a, b = prefix + "-a", prefix + "-b"
    events = [
        (a, 0, "tool.call", {"tool_name": "lookup", "total_tokens": 10}, 0.25),
        (b, 200, "approval.rejected", {"total_tokens": 3}, 0),
        (a, 300, "tool.call", '{"tool_name":"lookup","total_tokens":5,"cost_usd":0.5}', 0),
        (a, 800, "sandbox.exec", {}, 0),
        (b, 1_000, "run.failed", {}, 0),
        # Deliver the last millisecond of window one out of order.
        (a, MINUTE, "model.call", {"total_tokens": 7}, 0.125),
        (a, MINUTE - 1, "tool.failed", {}, 0),
        (b, MINUTE + 1, "tool.call", {"tool_name": "lookup", "total_tokens": 22}, 0.5),
        (b, MINUTE + 200, "tool.call", {"tool_name": "save"}, 0),
        (b, MINUTE + 300, "approval.rejected", {}, 0),
        (b, 2 * MINUTE - 1, "guardrail.blocked", {}, 0),
    ]
    windows = {
        (a, start):          (2, 0.25, 0.75, 1, 1, 0, 15),
        (b, start):          (0, 0.50, 0.00, 0, 0, 1, 3),
        (a, start + MINUTE): (0, 0.00, 0.125, 0, 0, 0, 7),
        (b, start + MINUTE): (2, 0.25, 0.50, 2, 0, 1, 22),
    }
    expected = {(tenant, window, name): value
                for (tenant, window), values in windows.items()
                for name, value in zip(METRICS, values, strict=True)}
    records = [dict(tenant_id=tenant, ts_ms=start + offset, event_type=kind,
                    payload=payload, cost_usd=cost)
               for tenant, offset, kind, payload, cost in events]
    return records, expected


def check_record(raw: bytes, prefix: str, expected: dict):
    try:
        row = json.loads(raw.decode("utf-8"))
    except (ValueError, AttributeError) as exc:
        raise ValueError(f"{SINK}: expected UTF-8 JSON, got {raw!r}") from exc
    if not isinstance(row, dict) or not isinstance(row.get("tenant_id"), str):
        raise ValueError(f"{SINK}: invalid metric object {row!r}")
    if not row["tenant_id"].startswith(prefix + "-"):
        return None
    if (set(row) != {"tenant_id", "metric", "value", "window_start", "window_end", "dims"}
            or row["dims"] != {} or not isinstance(row["metric"], str)
            or type(row["window_start"]) is not int or type(row["window_end"]) is not int
            or type(row["value"]) not in (float, int)):
        raise ValueError(f"{SINK}: invalid metric schema {row!r}")
    key = row["tenant_id"], row["window_start"], row["metric"]
    if key not in expected or row["window_end"] != row["window_start"] + MINUTE:
        raise ValueError(f"{SINK}: unexpected tenant, metric or window {row!r}")
    if not math.isclose(row["value"], expected[key], abs_tol=1e-9):
        raise ValueError(f"{key}: expected {expected[key]}, got {row['value']}")
    return key


def rest_get(rest_url, path):
    # The host's HTTP proxy should not handle the local Flink listener.
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(rest_url + path, timeout=5) as response:
        return json.load(response)


def wait_for_recovery(rest_url, job, checkpoint, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        latest = rest_get(rest_url, f"/jobs/{job}/checkpoints")["latest"]
        restored = latest.get("restored")
        completed = latest.get("completed")
        if (restored and restored["id"] >= checkpoint and completed
                and completed["id"] > restored["id"]):
            job_status(rest_url, job)
            return restored["id"], completed["id"]
        time.sleep(2)
    raise RuntimeError(f"no recovery from checkpoint {checkpoint} followed by a new checkpoint")


def job_status(rest_url: str, job_id: str | None):
    jobs = [j for j in rest_get(rest_url, "/jobs/overview")["jobs"] if j["name"] == JOB]
    active = [j for j in jobs if j["state"] == "RUNNING"]
    if not active and not job_id and (not jobs or any(
            j["state"] in {"CREATED", "INITIALIZING", "RESTARTING"} for j in jobs)):
        return None, None
    if len(active) != 1 or (job_id and active[0]["jid"] != job_id):
        states = [(j["jid"], j["state"]) for j in jobs]
        raise RuntimeError(f"expected one RUNNING {JOB}, job_id={job_id}, found {states}")
    jid = active[0]["jid"]
    latest = rest_get(rest_url, f"/jobs/{jid}/checkpoints")["latest"].get("completed")
    return jid, latest["id"] if latest else None


async def smoke(bootstrap: str, rest_url: str):
    from aiokafka import AIOKafkaConsumer, AIOKafkaProducer, TopicPartition

    jid = first = None
    print(f"Waiting for RUNNING {JOB} and a completed checkpoint", flush=True)
    while first is None:
        jid, first = await asyncio.to_thread(job_status, rest_url, jid)
        if first is None:
            await asyncio.sleep(2)
    print(f"job={jid} checkpoint={first}, connecting to Kafka", flush=True)
    async with AIOKafkaConsumer(bootstrap_servers=bootstrap, group_id=None,
                               enable_auto_commit=False, auto_offset_reset="none") as consumer:
        missing = {SOURCE, SINK} - await consumer.topics()
        if missing:
            raise RuntimeError(f"missing Kafka topics: {sorted(missing)}")
        partitions = sorted(consumer.partitions_for_topic(SOURCE))
        targets = [TopicPartition(SINK, p) for p in consumer.partitions_for_topic(SINK)]
        consumer.assign(targets)
        for tp, offset in (await consumer.end_offsets(targets)).items():
            consumer.seek(tp, offset)

        prefix = "smoke-" + uuid4().hex[:16]
        # Both windows must differ from the Kafka producer's current timestamp.
        start = (int(time.time() // 60) - 5) * MINUTE
        records, expected = fixture(prefix, start)
        pending = set(expected)
        async with AIOKafkaProducer(bootstrap_servers=bootstrap, acks="all",
                                    value_serializer=lambda row: json.dumps(row).encode()) as producer:
            print(f"tenants={prefix}-a/b start={start} partitions={partitions}", flush=True)
            for record in records:
                # Preserve per-tenant order even when the topic has many partitions.
                partition = partitions[0] if record["tenant_id"].endswith("-a") else partitions[-1]
                await producer.send_and_wait(SOURCE, record, partition=partition)

            tick = start + 2 * MINUTE + 15_000
            next_tick = next_status = 0
            while True:
                now = time.monotonic()
                if pending and now >= next_tick:
                    # Keep active readers advancing past the 10 s lateness bound
                    # while a reader without partitions waits for its idle timeout.
                    marker = dict(tenant_id="watermark-" + prefix, ts_ms=tick, event_type="tick")
                    for p in partitions:
                        await producer.send_and_wait(SOURCE, marker, partition=p)
                    tick += 1_000
                    next_tick = now + 4
                batch = await consumer.getmany(timeout_ms=1_000)
                for messages in batch.values():
                    for message in messages:
                        key = check_record(message.value, prefix, expected)
                        pending.discard(key)  # Recheck every at-least-once duplicate.
                if now >= next_status or not pending:
                    _, latest = await asyncio.to_thread(job_status, rest_url, jid)
                    if not pending and latest is not None and latest > first:
                        print(f"job={jid} RUNNING checkpoints={first}->{latest} "
                              f"metrics={len(expected)} tenants=2 windows_per_tenant=2", flush=True)
                        return jid, latest
                    if now >= next_status:
                        print(f"checkpoint={latest} missing={len(pending)} "
                              f"sample={sorted(pending)[:2]}", flush=True)
                        next_status = now + 10


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--minio-image", help="MinIO image with minio, mc and curl for S3 tests")
    parser.add_argument("--timeout", type=int, default=180, help="job verification deadline in seconds")
    args = parser.parse_args()
    try:
        run_local(args.timeout, args.minio_image)
    except asyncio.TimeoutError:
        raise SystemExit(f"FAIL {JOB}: timed out after {args.timeout}s, see progress above")
    except Exception as exc:
        raise SystemExit(f"FAIL {JOB}: {type(exc).__name__}: {exc}") from exc
