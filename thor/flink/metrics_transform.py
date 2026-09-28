"""风控指标聚合的纯函数部分——从 risk_job.py 拆出来单独成模块。

**为什么拆**：``risk_job.py`` 顶部无条件 ``import pyflink``，而 pyflink
是个几百 MB、要配 JVM 的重依赖，本仓的测试 venv（``.venv-test``）和 CI 都
没装它（只在 ``backend/flink/Dockerfile`` 构建出的 Flink 运行镜像里才有，
见 ``requirements-flink.txt``）。3A4 要求
``integration/legacy/backend_tests/test_flink_metrics_sink.py`` 对 JSON sink 的序列化形状做
「纯函数级」断言、不需要起 Flink——如果断言的函数还留在 risk_job.py 里，
测试文件光是 import 就会在收集阶段 ``ModuleNotFoundError: pyflink``。

这里的函数是 risk_job.py 里 ``parse_event()``/``AggregateWindow.process()``
聚合逻辑的原样迁移（逻辑不变，只是把"从 elements 算出 7 个指标"和"包成
Flink 要的 yield 序列"这两步拆成两个可以脱离 ProcessWindowFunction 单独调
用的函数）。risk_job.py 反过来 import 这个模块，不是复制粘贴出两份口径
——修一处，两边同步生效。

``EXPECTED_METRICS`` 的 7 个指标名与 ``app.eventbus.risk_consumer`` 里同名
常量必须一致（消费端按这个集合判断"一个窗口的指标是否到齐"）——测试文件
会做交叉校验，这里不重复 import risk_consumer（避免这个纯函数模块被拖
进 aiokafka/app.config 依赖链）。
"""
from __future__ import annotations

import json

FAIL_EVENTS = {"tool.failed", "run.failed", "guardrail.blocked", "budget.exceeded"}

# 顺序即 risk_job.py 原 AggregateWindow.process() 里 metrics dict 的插入顺序，
# 无实际语义意义（Doris/JSON 都不依赖顺序），只是保持一份权威列表供测试比对。
EXPECTED_METRICS = (
    "tool_call_rate", "error_rate", "cost_per_min", "distinct_tools",
    "sandbox_exec_rate", "approval_denied", "token_rate",
)


def parse_event(raw: str):
    """run-events-json 一行 → (tenant_id, ts_ms, event_type, tool_name,
    cost_usd, total_tokens) 六元组，解析失败返回 None（risk_job.py 里紧跟
    的 ``.filter(lambda x: x is not None)`` 会把 None 过滤掉）。"""
    try:
        ev = json.loads(raw)
        payload = ev.get("payload")
        p = json.loads(payload) if isinstance(payload, str) else (payload or {})
        return (
            ev["tenant_id"],
            int(ev["ts_ms"]),
            ev["event_type"],
            p.get("tool_name") or "",
            float(ev.get("cost_usd") or p.get("cost_usd") or 0.0),
            int(p.get("total_tokens") or 0),
        )
    except Exception:
        return None


def aggregate_metrics(elements) -> dict[str, float]:
    """给一个窗口内 ``parse_event()`` 输出的六元组序列，算出 7 个指标的
    name→value 字典（原 ``AggregateWindow.process()`` 的核心计算，剥离了
    Flink ``ProcessWindowFunction``/``ctx.window()`` 外壳）。"""
    tool_calls = errors = sandbox_execs = approval_denied = total = 0
    cost = 0.0
    tokens = 0
    tools: set[str] = set()

    for (_tid, _ts, etype, tool, c, tok) in elements:
        total += 1
        cost += c
        tokens += tok
        if etype == "tool.call":
            tool_calls += 1
            if tool:
                tools.add(tool)
        if etype in FAIL_EVENTS:
            errors += 1
        if etype == "sandbox.exec":
            sandbox_execs += 1
        if etype == "approval.rejected":
            approval_denied += 1

    return {
        "tool_call_rate": float(tool_calls),
        "error_rate": errors / total if total else 0.0,
        "cost_per_min": cost,
        "distinct_tools": float(len(tools)),
        "sandbox_exec_rate": float(sandbox_execs),
        "approval_denied": float(approval_denied),
        "token_rate": float(tokens),
    }


def build_metric_records(tenant_id: str, window_start: int, window_end: int,
                          metrics: dict[str, float]) -> list[dict]:
    """把 7 个指标展开成 7 条独立记录——每条记录的形状必须和
    ``app.eventbus.risk_consumer.WindowBuckets.add()`` 期望的
    ``{tenant_id, window_start, metric, value}`` 键集合兼容（消费端按
    ``m["tenant_id"]``/``m["window_start"]``/``m["metric"]``/``m["value"]``
    取值），也是 Doris routine load 的 jsonpaths 要抽取的字段集合
    （见 ``backend/analytics/ingest/routine_load.py`` 新增的
    ``rl_fact_risk_metrics``）。``dims`` 恒为空字典——risk_job.py 当前没有
    任何维度扩展信号源，字段先占位，语义与原实现一致。"""
    return [
        {
            "tenant_id": tenant_id,
            "window_start": window_start,
            "window_end": window_end,
            "metric": name,
            "value": value,
            "dims": {},
        }
        for name, value in metrics.items()
    ]


def serialize_metric_record(record: dict) -> str:
    """给 Kafka ``SimpleStringSchema`` sink 用的纯 JSON 序列化（无 schema
    registry、无 Confluent wire format——这个 topic 的实际序列化形态一直
    是 JSON，见 ``docs/phase3/adr/ADR-02-doris-table-model.md``
    「risk-metrics 实际序列化形态」一节）。"""
    return json.dumps(record, ensure_ascii=False)
