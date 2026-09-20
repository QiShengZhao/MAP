"""3A4-1/2：Flink → risk-metrics → routine load → fact_risk_metrics 落地
路径的测试。

治「risk-metrics 24h 即焚、消费端内存攒批即弃」（plan.md §2.2 断点 4）——
本文件覆盖新加的持久化路径，**不**覆盖/不改动 risk_consumer.py 的实时判定
路径（那条路径行为不变，见 backend/flink/risk_job.py 模块 docstring）。

三层，覆盖范围逐层缩小：

1. 纯函数序列化形状（parse_event/aggregate_metrics/build_metric_records/
   serialize_metric_record）——``metrics_transform.py`` 是从
   ``risk_job.py`` 拆出来的 pyflink-free 部分。**为什么必须拆**：pyflink
   是几百 MB、要配 JVM 的重依赖，只在 ``backend/flink/Dockerfile`` 构建出
   的运行镜像里装，测试 venv（``.venv-test``）和 CI 都没有——如果这些函数
   还留在 risk_job.py 里（顶部无条件 ``import pyflink``），本文件光是
   import 就会在收集阶段 ``ModuleNotFoundError``。risk_job.py 本身（含
   pyflink 胶水代码）不在本文件覆盖范围，只能在真机起 Flink 栈时验证
   （见交付报告「真机验证」一节）。
2. routine load 配置断言（``routine_load.JOBS["rl_fact_risk_metrics"]``
   SQL 文本结构）——不需要连接 Doris。
3. ``@pytest.mark.integration``：真连 Doris，``SELECT COUNT(*) FROM
   fact_risk_metrics``。Doris 不可达时 skip（不是 fail），同
   ``test_doris_reconciliation.py`` 的既有模式。
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

# metrics_transform.py 在 backend/flink/ 下，不是一个包（risk_job.py 是靠
# `flink run --python risk_job.py` 直接跑的脚本，不走包导入）——用仓库既有
# 惯例（routine_load.py/apply_ddl.py 都这么干）：把目录塞进 sys.path 再
# 裸 import 模块名，不新建 __init__.py 改变 backend/flink/ 的包语义。
_FLINK_DIR = Path(__file__).resolve().parent.parent / "flink"
if str(_FLINK_DIR) not in sys.path:
    sys.path.insert(0, str(_FLINK_DIR))

from metrics_transform import (  # noqa: E402
    EXPECTED_METRICS, aggregate_metrics, build_metric_records, parse_event,
    serialize_metric_record)

from thor.analytics import doris_client  # noqa: E402
from thor.analytics.ingest import routine_load  # noqa: E402

_SKIP_REASON = (
    "Doris 不可达——本用例需要真实 docker-compose 栈（doris-fe/doris-be）"
    "在跑，CI 环境预期跳过，不是失败")


# ================================================================
# 1. parse_event
# ================================================================

def _run_event(event_type: str, **overrides) -> str:
    base = {
        "tenant_id": "t1", "ts_ms": 1_700_000_000_000,
        "event_type": event_type, "payload": json.dumps({}),
    }
    base.update(overrides)
    return json.dumps(base)


def test_parse_event_extracts_core_fields():
    raw = _run_event("tool.call", payload=json.dumps({"tool_name": "search"}))
    assert parse_event(raw) == ("t1", 1_700_000_000_000, "tool.call", "search", 0.0, 0)


def test_parse_event_cost_prefers_top_level_over_payload():
    raw = _run_event("model.call", cost_usd=0.02, payload=json.dumps({"cost_usd": 0.5}))
    assert parse_event(raw)[4] == 0.02


def test_parse_event_cost_falls_back_to_payload():
    raw = _run_event("model.call", payload=json.dumps({"cost_usd": 0.5}))
    assert parse_event(raw)[4] == 0.5


def test_parse_event_malformed_json_returns_none():
    assert parse_event("not json") is None


def test_parse_event_missing_required_field_returns_none():
    assert parse_event(json.dumps({"tenant_id": "t1"})) is None


# ================================================================
# 2. aggregate_metrics
# ================================================================

def test_aggregate_metrics_matches_risk_consumer_expected_set():
    """两端契约：metrics_transform.EXPECTED_METRICS 必须跟消费端
    thor.data.eventbus.risk_consumer.EXPECTED_METRICS 完全一致——错一个字段名，
    WindowBuckets.add() 就永远攒不齐一个窗口（见 risk_consumer.py:17-18/
    31）。风控实时判定路径本身不在本任务改动范围，这条测试只是给它加一道
    回归防护。"""
    from thor.data.eventbus.risk_consumer import EXPECTED_METRICS as CONSUMER_EXPECTED
    assert set(EXPECTED_METRICS) == CONSUMER_EXPECTED


def test_aggregate_metrics_computes_seven_metrics():
    elements = [
        ("t1", 1, "tool.call", "search", 0.01, 10),
        ("t1", 2, "tool.call", "search", 0.0, 0),   # 同名工具，distinct_tools 不应重复计数
        ("t1", 3, "tool.call", "browse", 0.0, 5),
        ("t1", 4, "run.failed", "", 0.0, 0),
        ("t1", 5, "sandbox.exec", "", 0.0, 0),
        ("t1", 6, "approval.rejected", "", 0.0, 0),
    ]
    metrics = aggregate_metrics(elements)
    assert set(metrics) == set(EXPECTED_METRICS)
    assert metrics["tool_call_rate"] == 3.0
    assert metrics["distinct_tools"] == 2.0
    assert metrics["error_rate"] == pytest.approx(1 / 6)
    assert metrics["cost_per_min"] == pytest.approx(0.01)
    assert metrics["sandbox_exec_rate"] == 1.0
    assert metrics["approval_denied"] == 1.0
    assert metrics["token_rate"] == 15.0


def test_aggregate_metrics_empty_window_no_division_by_zero():
    metrics = aggregate_metrics([])
    assert all(v == 0.0 for v in metrics.values())


# ================================================================
# 3. build_metric_records / serialize_metric_record
# ================================================================

def test_build_metric_records_expands_to_seven_records():
    metrics = aggregate_metrics([("t1", 1, "tool.call", "x", 0.1, 1)])
    records = build_metric_records("t1", 1_700_000_000_000, 1_700_000_060_000, metrics)
    assert len(records) == len(EXPECTED_METRICS)
    assert {r["metric"] for r in records} == set(EXPECTED_METRICS)


def test_build_metric_records_shape_matches_risk_consumer_contract():
    """thor.data.eventbus.risk_consumer.WindowBuckets.add() 直接用
    m["tenant_id"]/m["window_start"]/m["metric"]/m["value"] 取值——记录形状
    变了，实时判定路径会静默拿不到指标（不抛异常，只是攒不齐窗口）。"""
    metrics = aggregate_metrics([])
    records = build_metric_records("t1", 1_700_000_000_000, 1_700_000_060_000, metrics)
    for r in records:
        assert set(r) == {"tenant_id", "window_start", "window_end", "metric", "value", "dims"}
        assert r["tenant_id"] == "t1"
        assert r["window_start"] == 1_700_000_000_000
        assert r["window_end"] == 1_700_000_060_000
        assert isinstance(r["value"], float)
        assert r["dims"] == {}


def test_serialize_metric_record_round_trips_json():
    record = {"tenant_id": "t1", "window_start": 1, "window_end": 2,
              "metric": "cost_per_min", "value": 0.5, "dims": {}}
    assert json.loads(serialize_metric_record(record)) == record


def test_serialize_metric_record_is_plain_json_not_confluent_avro():
    """回归防护：risk-metrics 落 Kafka 必须保持纯 JSON，不能悄悄变成
    Confluent Avro wire format（首字节固定 0x00 + 4B schema id）——一旦变了,
    thor.data.eventbus.risk_consumer.py 的 json.loads(m.value) 会在生产环境对
    每条消息报错。这正是 routine load 选路的前提（见 risk_job.py 模块
    docstring / routine_load.py 模块 docstring 第 3 节 / ADR-02）。"""
    record = {"tenant_id": "t1", "window_start": 1, "window_end": 2,
              "metric": "cost_per_min", "value": 0.5, "dims": {}}
    raw = serialize_metric_record(record).encode("utf-8")
    assert raw[0:1] != b"\x00"
    json.loads(raw)  # 必须能被 risk_consumer.py 实际调用的 json.loads 解析


# ================================================================
# 4. routine load 配置（不连 Doris）
# ================================================================

def test_routine_load_job_registered():
    assert "rl_fact_risk_metrics" in routine_load.JOBS


def test_routine_load_job_consumes_existing_risk_metrics_topic_as_json():
    """选路论证的可执行版本：直接消费既有 risk-metrics topic，format=json，
    不经过任何桥接 topic（risk-metrics 从一开始就不是 Avro，跟
    domain-events 的情况不同，不需要 domain_events_bridge.py 那种转码）。"""
    sql = routine_load.JOBS["rl_fact_risk_metrics"]
    assert "ON fact_risk_metrics" in sql
    assert '"format" = "json"' in sql
    assert '"kafka_topic" = "risk-metrics"' in sql
    assert "risk-metrics-json" not in sql


def test_routine_load_job_maps_all_source_fields():
    sql = routine_load.JOBS["rl_fact_risk_metrics"]
    for path in ("$.tenant_id", "$.window_start", "$.window_end", "$.metric",
                 "$.value", "$.dims"):
        assert path in sql


def test_routine_load_job_derives_dt_and_datetime_columns():
    sql = routine_load.JOBS["rl_fact_risk_metrics"]
    assert "dt = from_unixtime(window_start_ms/1000" in sql
    assert "window_start = from_unixtime(window_start_ms/1000)" in sql
    assert "window_end = from_unixtime(window_end_ms/1000)" in sql


# ================================================================
# 5. 真机集成（Doris 不可达则 skip）
# ================================================================

@pytest.mark.integration
def test_fact_risk_metrics_table_queryable_if_doris_reachable():
    if not doris_client.ping():
        pytest.skip(_SKIP_REASON)
    conn = doris_client.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) AS c FROM fact_risk_metrics")
            row = cur.fetchone()
        assert row["c"] >= 0
    finally:
        conn.close()
