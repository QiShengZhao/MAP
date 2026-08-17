"""3A3 · Raw Lake 三桶分层 + Parquet 双写 + 事件归档——测试。

分两类：
1. 纯逻辑（key 拼接、批次判定、env/时间兜底、Parquet 列 schema 的行数/列名）
   不依赖真实 MinIO/Kafka，任何环境都能跑，不加 marker。
2. 真正落盘/读回的断言标 ``@pytest.mark.integration`` + 运行期 MinIO 可达性
   探测（探测失败自动 skip，不是本地永远跳过——按任务要求这里**真跑**，本
   地起了 MinIO 就该真的连上去验证）。Kafka 侧全部 mock（不起真实
   broker，只替换 ``AIOKafkaConsumer``），MinIO 侧全部走真实对象存储读写，
   不 mock ``object_storage``——这正是"真实验证"要覆盖的那一半。
"""
from __future__ import annotations

import io
import json
import urllib.request
from datetime import datetime, timezone

import pyarrow.parquet as pq
import pytest
from sqlalchemy import select

from app.config import settings
from app.domain.models import (AgentTrajectory, Run, RunEvent, RunStatus,
                               Session, Tenant)
from app.eventbus import event_archiver
from app.infra import lake
from app.infra.object_storage import object_storage
from app.platform_services.trajectory_archive import (_steps_to_parquet_bytes,
                                                       archive_run, build_steps,
                                                       trajectory_key,
                                                       trajectory_parquet_key)

# 本次任务专用起的验证用 MinIO（见任务报告"真实验证"一节：本机默认
# localhost:9000 被一个无关的共享 minio-server 容器占用且凭据不同，不能
# 直接复用；这里显式起一个独立端口的容器）。可用环境变量覆盖，方便换一台
# 机器时不用改代码。
import os  # noqa: E402

MINIO_TEST_ENDPOINT = os.environ.get("LAKE_TEST_S3_ENDPOINT",
                                     "http://localhost:19000")
MINIO_TEST_ACCESS_KEY = os.environ.get("LAKE_TEST_S3_ACCESS_KEY", "minioadmin")
MINIO_TEST_SECRET_KEY = os.environ.get("LAKE_TEST_S3_SECRET_KEY", "minioadmin")


def _minio_reachable() -> bool:
    try:
        urllib.request.urlopen(f"{MINIO_TEST_ENDPOINT}/minio/health/live",
                               timeout=2)
        return True
    except Exception:
        return False


requires_minio = pytest.mark.skipif(
    not _minio_reachable(),
    reason=f"MinIO not reachable at {MINIO_TEST_ENDPOINT} — 本地未起验证容器，"
          f"integration 测试组按约定跳过")


@pytest.fixture
def minio_endpoint(monkeypatch):
    monkeypatch.setattr(settings, "S3_ENDPOINT", MINIO_TEST_ENDPOINT)
    monkeypatch.setattr(settings, "S3_ACCESS_KEY", MINIO_TEST_ACCESS_KEY)
    monkeypatch.setattr(settings, "S3_SECRET_KEY", MINIO_TEST_SECRET_KEY)
    return MINIO_TEST_ENDPOINT


@pytest.fixture(autouse=True)
def _clean_lake_cache():
    """``lake._ensured`` 是进程级缓存，测试间必须互相隔离，否则第一个用例
    ensure 过的桶会让后面的用例看不到真实的"第一次调用"路径。"""
    lake._reset_for_tests()
    yield
    lake._reset_for_tests()


async def _seed_run(db, *, tenant="t-lake", run_id="run-lake-1") -> Run:
    db.add(Tenant(id=tenant, name="lake", slug=f"lake-{run_id}"))
    db.add(Session(id=f"sess-{run_id}", tenant_id=tenant,
                   workspace_id=f"ws-{run_id}", user_id="u-1"))
    run = Run(id=run_id, tenant_id=tenant, session_id=f"sess-{run_id}",
             user_id="u-1", status=RunStatus.completed,
             agent_config={"name": "pricing-agent"},
             usage={"prompt_tokens": 100, "completion_tokens": 20},
             finished_at=datetime(2026, 8, 17, 6, 0, 0))
    db.add(run)
    for seq, (etype, payload) in enumerate([
        ("model.provider", {"provider": "deepseek", "model": "deepseek-chat"}),
        ("tool.call", {"id": "c1", "name": "commerce.pricing.set",
                       "args": {"sku": "SKU-1", "price_cents": 999}}),
        ("tool.result", {"id": "c1", "name": "commerce.pricing.set",
                         "output": "ok"}),
        ("run.completed", {"content": "done", "usage": {}}),
    ], start=1):
        db.add(RunEvent(tenant_id=tenant, run_id=run_id, seq=seq,
                        type=etype, payload=payload,
                        created_at=datetime(2026, 8, 17, 6, 0, seq)))
    await db.commit()
    return run


# ================================================================
# 纯逻辑：不需要 MinIO/Kafka
# ================================================================

def test_trajectory_parquet_key_same_partition_as_ndjson():
    when = datetime(2026, 8, 17, 3, 0, 0)
    ndjson_key = trajectory_key("prod", "t-1", "r-1", when)
    parquet_key = trajectory_parquet_key("prod", "t-1", "r-1", when)
    assert parquet_key == ndjson_key.replace(".jsonl", ".parquet")
    assert parquet_key == "trajectories/prod/t-1/2026/08/17/r-1.parquet"


def test_steps_to_parquet_row_count_matches_steps_and_columns_present():
    run = Run(id="run-pq-1", tenant_id="t-pq", session_id="sess-pq",
             user_id="u-1", status=RunStatus.completed,
             agent_config={"name": "pricing-agent"}, usage={})
    events = [
        RunEvent(tenant_id="t-pq", run_id=run.id, seq=1, type="tool.call",
                payload={"id": "c1", "name": "commerce.pricing.set",
                         "args": {"sku": "SKU-1"}},
                created_at=datetime(2026, 8, 17, 1, 0, 1)),
        RunEvent(tenant_id="t-pq", run_id=run.id, seq=2, type="tool.result",
                payload={"id": "c1", "name": "commerce.pricing.set",
                         "output": "ok"},
                created_at=datetime(2026, 8, 17, 1, 0, 2)),
        RunEvent(tenant_id="t-pq", run_id=run.id, seq=3, type="run.completed",
                payload={"content": "done"},
                created_at=datetime(2026, 8, 17, 1, 0, 3)),
    ]
    steps = build_steps(run, events, signals={"margin_rate": 0.31})
    body = _steps_to_parquet_bytes(steps, tenant_id="t-pq", env="prod")

    table = pq.read_table(io.BytesIO(body))
    assert table.num_rows == len(steps) == 2, (
        "行数必须等于 build_steps 产出的 step 数——tool.call/tool.result 合并"
        "成一个 step，run.completed 单独一个 step，共两行")
    expected_cols = {
        "run_id", "step", "ts", "role",
        "context_digest_signals", "context_digest_memory_ids",
        "context_digest_objective_id", "decision_id", "env", "tenant_id",
    }
    assert expected_cols <= set(table.column_names)

    rows = table.to_pylist()
    call_row = next(r for r in rows if r["role"] == "assistant")
    assert call_row["env"] == "prod"
    assert call_row["tenant_id"] == "t-pq"
    assert json.loads(call_row["context_digest_signals"]) == {"margin_rate": 0.31}
    assert json.loads(call_row["tool_call"])["name"] == "commerce.pricing.set"


def test_event_archive_key_layout():
    when = datetime(2026, 8, 17, 13, 5, 0)
    key = event_archiver.event_archive_key("run-events", "prod", when, "b1")
    assert key == "events/run-events/prod/2026/08/17/13/b1.ndjson"


def test_extract_env_defaults_to_prod_when_missing():
    assert event_archiver._extract_env({}) == "prod"
    assert event_archiver._extract_env({"env": "sim"}) == "sim"


def test_event_time_uses_run_event_ts_ms():
    when = event_archiver._event_time(
        settings.KAFKA_TOPIC_RUN_EVENTS, {"ts_ms": 1_755_000_000_000}, 0)
    assert when == datetime.fromtimestamp(1_755_000_000_000 / 1000,
                                          tz=timezone.utc)


def test_event_time_falls_back_to_message_timestamp_on_bad_occurred_at():
    when = event_archiver._event_time(
        settings.KAFKA_TOPIC_DOMAIN_EVENTS,
        {"occurred_at": "not-a-date"}, 1_723_900_000_000)
    assert when == datetime.fromtimestamp(1_723_900_000_000 / 1000,
                                          tz=timezone.utc)


def test_should_flush_by_size():
    key = ("t", "prod", datetime(2026, 8, 17))
    buckets = {key: [b"x"] * event_archiver.BATCH_MAX_EVENTS}
    started = {key: 0.0}
    assert event_archiver._should_flush(buckets, started, now_mono=0.0) is True


def test_should_flush_by_age():
    key = ("t", "prod", datetime(2026, 8, 17))
    buckets = {key: [b"x"]}
    started = {key: 0.0}
    assert event_archiver._should_flush(
        buckets, started, now_mono=event_archiver.FLUSH_INTERVAL_SEC + 1) is True
    assert event_archiver._should_flush(buckets, started, now_mono=1.0) is False


def test_should_flush_empty_buckets_is_false():
    assert event_archiver._should_flush({}, {}, now_mono=1e9) is False


# ================================================================
# 真实验证：需要本机真起的 MinIO（integration + 运行期可达性探测）
# ================================================================

@requires_minio
@pytest.mark.integration
@pytest.mark.asyncio
async def test_ensure_buckets_idempotent(minio_endpoint):
    lake._reset_for_tests()
    await lake.ensure_buckets()
    lake._reset_for_tests()
    await lake.ensure_buckets()  # 缓存清空后重新真跑一遍，验证 head_bucket/
    # create_bucket/put_bucket_lifecycle_configuration 反复调用不报错

    for bucket in lake.ALL_BUCKETS:
        async with object_storage._client() as s3:
            await s3.head_bucket(Bucket=bucket)  # 不抛异常即证明桶真的存在


@requires_minio
@pytest.mark.integration
@pytest.mark.asyncio
async def test_trajectory_parquet_double_write_readable(db_session,
                                                         minio_endpoint):
    """真实端到端：真实归档一次 run，NDJSON + Parquet 都落到真实 MinIO，
    读回 Parquet 校验行数=step 数——出口验收 §5「真实验证」的核心证据。"""
    await object_storage.ensure_bucket()  # agent-artifacts，模拟 main.py 启动钩子
    run = await _seed_run(db_session)

    assert await archive_run(db_session, run) is True
    await db_session.commit()

    row = await db_session.scalar(select(AgentTrajectory).where(
        AgentTrajectory.run_id == run.id))
    assert row is not None and row.turns

    when = run.finished_at
    ndjson_key = trajectory_key("prod", run.tenant_id, run.id, when)
    parquet_key = trajectory_parquet_key("prod", run.tenant_id, run.id, when)

    # 3A3 验收裁定：NDJSON 也落 map-raw（batch3A-plan §5「新写入切到
    # map-raw」）。此前从默认桶读之所以能过，是因为固定 run id 让上一轮验证
    # 的陈旧对象顶了包——干净 MinIO 上会红，是假绿。
    ndjson_bytes = await object_storage.get(ndjson_key, bucket=lake.RAW_BUCKET)
    parquet_bytes = await object_storage.get(parquet_key, bucket=lake.RAW_BUCKET)

    ndjson_lines = [ln for ln in ndjson_bytes.decode("utf-8").splitlines() if ln]
    table = pq.read_table(io.BytesIO(parquet_bytes))

    assert table.num_rows == len(ndjson_lines) == len(row.turns), (
        "Parquet 行数、NDJSON 行数、DB 落库的 turns 长度三者必须一致——"
        "同一份 steps 数据的三份独立副本")

    first = table.to_pylist()[0]
    assert first["run_id"] == run.id
    assert first["env"] == "prod"
    assert first["tenant_id"] == run.tenant_id


@requires_minio
@pytest.mark.integration
@pytest.mark.asyncio
async def test_event_archiver_batches_and_writes_real_objects(minio_endpoint,
                                                               monkeypatch):
    """Kafka 侧全 mock（fake consumer，不起真实 broker）；MinIO 侧真写真读
    ——验证攒批（达到 BATCH_MAX_EVENTS 立即整批落盘）与对象 key 布局。"""
    monkeypatch.setattr(settings, "EVENT_ARCHIVER_ENABLED", True)
    monkeypatch.setattr(event_archiver, "BATCH_MAX_EVENTS", 3)

    async def _noop_beat(name):
        return None

    import app.platform_services.pipeline_health as ph
    monkeypatch.setattr(ph, "beat", _noop_beat)

    when = datetime(2026, 8, 17, 9, 30, 0, tzinfo=timezone.utc)
    ts_ms = int(when.timestamp() * 1000)
    run_events = [
        {"event_id": f"re-{i}", "run_id": "r-1", "tenant_id": "t-1", "seq": i,
         "event_type": "tool.call", "ts_ms": ts_ms, "payload": "{}"}
        for i in range(3)
    ]

    class _FakeMsg:
        def __init__(self, value: bytes, timestamp_ms: int):
            self.value = value
            self.headers = []
            self.timestamp = timestamp_ms

    class _FakeTP:
        def __init__(self, topic: str):
            self.topic = topic

    class _StopLoop(Exception):
        pass

    class _FakeConsumer:
        def __init__(self, batches):
            self._batches = list(batches)
            self.commits = 0
            self.stopped = False

        async def start(self):
            pass

        async def stop(self):
            self.stopped = True

        async def getmany(self, timeout_ms=1000, max_records=1000):
            if not self._batches:
                raise _StopLoop()
            return self._batches.pop(0)

        async def commit(self):
            self.commits += 1

    tp = _FakeTP(settings.KAFKA_TOPIC_RUN_EVENTS)
    msgs = [_FakeMsg(json.dumps(e).encode("utf-8"), ts_ms) for e in run_events]
    fake_consumer = _FakeConsumer([{tp: msgs}])
    monkeypatch.setattr(event_archiver, "AIOKafkaConsumer",
                        lambda *a, **kw: fake_consumer)

    hour = when.replace(minute=0, second=0, microsecond=0)
    prefix = (f"events/{settings.KAFKA_TOPIC_RUN_EVENTS}/prod/"
             f"{hour:%Y}/{hour:%m}/{hour:%d}/{hour:%H}/")
    await lake.ensure_buckets((lake.RAW_BUCKET,))
    async with object_storage._client() as s3:
        # 清掉这个前缀下任何遗留对象——MinIO 验证容器跨测试进程调用持久化
        # 数据（没有每次重开的临时卷），重复跑本文件会在同一个前缀下累积
        # 上一轮留下的批次对象，下面「应恰好落一个」的断言需要一个干净前缀
        # 才有意义，不是在测归档器本身要有这个清理行为。
        stale = await s3.list_objects_v2(Bucket=lake.RAW_BUCKET, Prefix=prefix)
        for o in stale.get("Contents", []):
            await s3.delete_object(Bucket=lake.RAW_BUCKET, Key=o["Key"])

    with pytest.raises(_StopLoop):
        await event_archiver._run_once()

    assert fake_consumer.commits >= 1, "攒够一批落盘后必须提交位点"
    assert fake_consumer.stopped is True

    async with object_storage._client() as s3:
        resp = await s3.list_objects_v2(Bucket=lake.RAW_BUCKET, Prefix=prefix)
    keys = [o["Key"] for o in resp.get("Contents", [])]
    assert len(keys) == 1, f"应恰好落一个批次对象，实际 {keys}"

    written = await object_storage.get(keys[0], bucket=lake.RAW_BUCKET)
    lines = [json.loads(ln) for ln in written.decode("utf-8").splitlines() if ln]
    assert len(lines) == 3
    assert {ln["event_id"] for ln in lines} == {"re-0", "re-1", "re-2"}
