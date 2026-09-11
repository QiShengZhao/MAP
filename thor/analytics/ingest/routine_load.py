"""3A2-3 ①：routine load 定义脚本（run-events / domain-events → 事实表）。

三种摄取机制，分开走（原因见各自 job 定义前的注释）：

1. run-events 系（fact_agent_runs/fact_model_calls/fact_tool_calls/
   fact_retrievals/fact_handoffs）：消费 ``run-events-json`` topic
   （event-relay 在 ``RELAY_MIRROR_JSON=true`` 时把 run-events 镜像成的
   纯 JSON topic，Flink risk_job 已经在用这个 topic——本仓摄取新增的是
   "谁来消费"，不是新开一个 JSON 镜像通道）。format=json，逐 event_type
   过滤到各自的事实表。

2. domain-events：**实测偏离原计划，记入 ADR-02**——原计划是直接消费
   ``domain-events`` 原始 topic（format=avro +
   confluent.schema.registry.url），但实测建 routine load 时 Doris 报
   ``confluent.schema.registry.url is invalid property``：这个 Doris
   版本的 routine load 只原生支持 CSV/JSON，Avro/Protobuf 需要额外部署
   「Doris Kafka Connector」（独立 Kafka Connect 组件），本次未部署。改为
   消费 ``domain-events-json``——``analytics.ingest.domain_events_bridge``
   新增的桥接 topic（复用 ``app.eventbus.avro_serde.avro_decode`` 真实解码
   ``domain-events`` 的 Avro 消息，转发出 JSON），与 run-events 系同一套
   format=json 机制，不碰 eventbus/。

3. risk-metrics（3A4-1 新增，fact_risk_metrics）：**不需要桥接**——
   ``eventbus/schemas.py`` 的 ``SUBJECTS["risk-metrics-value"]`` 虽然声明了
   ``RISK_METRIC_V1`` 这个 Avro schema，但全仓没有任何生产者真的对这个
   subject 调用过 ``avro_encode()``；``backend/flink/risk_job.py`` 的
   ``KafkaSink`` 用的是 ``SimpleStringSchema`` + ``json.dumps``，
   ``app.eventbus.risk_consumer.py`` 消费同一个 topic 时也是直接
   ``json.loads(m.value)``——如果这个 topic 真是 Confluent Avro wire
   format，risk_consumer 每条消息都会在 ``json.loads`` 处抛异常，而它是
   docker-compose 里跑着的生产服务（``risk-consumer``），这本身就是
   "topic 实际是 JSON" 的运行时证据。所以 risk-metrics 直接按 format=json
   建 routine load，不必像 domain-events 那样先经一个桥接 topic 转码——
   两者看似同构（"Doris 不支持 Avro，所以要转 JSON"），但 risk-metrics 从
   一开始就不是 Avro，不存在"转"的必要。详见
   ``docs/phase3/adr/ADR-02-doris-table-model.md``。

Kafka broker 地址一律 ``kafka:29092``（compose 内网，容器间通信）——这是
Doris BE 发起消费连接时用的地址，不是本脚本自己连 Kafka（本脚本只通过
Doris FE 的 MySQL 协议下发 CREATE ROUTINE LOAD 语句，真正的 Kafka 消费在
Doris BE 进程里发生）。

== DROP TABLE 会静默废掉 routine load（2026-08-17 实测踩到）=============

``DROP TABLE t`` 会把以 ``t`` 为目标的 routine load 直接置为 **CANCELLED**，
``ReasonOfStateChanged: ErrorReason{code = 6, msg='table does not exist'}``。
**重新建回同名表不会让它自动恢复**——job 永久停在 CANCELLED，而
``SHOW ROUTINE LOAD``（不带 ALL）根本不列 CANCELLED 的 job，于是表面上"一切
正常"，实际该表已经断流。要看见它必须 ``SHOW ALL ROUTINE LOAD``。

真实案例：3A6-2 修 ``fact_domain_events`` 的 MoW 冷存策略误设时，唯一干净路
径是 DROP + 重跑 ddl/（见 ddl/007_storage_policy_mount.sql 的记录）。表重建
成功、DDL 复核无残留，但 ``rl_fact_domain_events`` 被连带取消且无人重建，
``fact_domain_events`` 就此 0 行入库，直到 3A 收尾复核时才被发现。**修一个
东西静默弄坏相邻的东西**，是本仓反复出现的形态。

恢复办法：重跑 ``python -m analytics.ingest.routine_load --create``。
``create_all()`` 用 ``SHOW ROUTINE LOAD`` 判重，CANCELLED 的 job 不在其中，
因此会被重新创建（同名复用可行，已实测）。任何一次 DROP TABLE 之后都应该
顺手跑一次。

**已知缺口（未修）**：没有任何东西在监控 routine load 的存活。一个 job 被取
消 = 该表静默断流，既不报警也不出现在 ``SHOW ROUTINE LOAD`` 里。
``app/platform_services/pipeline_health.py`` 是本仓既有的管道健康上报机制，
routine load 应该接进去（用 ``SHOW ALL ROUTINE LOAD`` 判 State，只要不是
RUNNING/NEED_SCHEDULE 就算不健康），但该文件本轮由另一条并行任务占用，留作
3A 之后的收尾项。

用法::

    .venv-test/Scripts/python.exe backend/analytics/ingest/routine_load.py --create
    .venv-test/Scripts/python.exe backend/analytics/ingest/routine_load.py --status
    .venv-test/Scripts/python.exe backend/analytics/ingest/routine_load.py --stop <job_name>
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

_BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))

from thor.analytics import doris_client  # noqa: E402

KAFKA_BROKER_LIST = "kafka:29092"

# ---------------------------------------------------------------- run-events 系
# 公共 jsonpaths：v3 事件顶层字段全量（见 eventbus/schemas.py RUN_EVENT_V3），
# 各 job 只是对同一份字段做不同的 WHERE 过滤 + 落到不同的表。
_RUN_EVENT_JSONPATHS = [
    "$.event_id", "$.run_id", "$.tenant_id", "$.seq", "$.event_type",
    "$.ts_ms", "$.payload", "$.agent_name", "$.cost_usd", "$.env",
    "$.agent_version", "$.playbook_version", "$.prompt_version",
    "$.workflow_version", "$.tool_version", "$.tokens_in", "$.tokens_out",
    "$.latency_ms",
]
_RUN_EVENT_TEMP_COLS = [
    "event_id", "run_id", "tenant_id", "seq", "event_type", "ts_ms",
    "payload", "agent_name", "cost_usd", "env", "agent_version",
    "playbook_version", "prompt_version", "workflow_version", "tool_version",
    "tokens_in", "tokens_out", "latency_ms",
]


def _run_events_job(name: str, table: str, where: str, extra_columns: str,
                    group_id: str) -> str:
    columns = ", ".join(_RUN_EVENT_TEMP_COLS)
    jsonpaths = ",".join(f'\\"{p}\\"' for p in _RUN_EVENT_JSONPATHS)
    # 子句顺序是实测出来的（本 Doris 4.0.8-rc02 版本，与部分公开文档示例的
    # 顺序不一致，以实测为准）：COLUMNS(...) 和 WHERE 是同一个逗号分隔的
    # load_property 列表里的两项，COLUMNS 后面要跟一个逗号再接 WHERE；
    # PROPERTIES 必须在 FROM KAFKA **之前**，不是之后（反了会报
    # "mismatched input 'PROPERTIES' expecting {{<EOF>, ';'}}"）。完整顺序：
    # COLUMNS(...), WHERE ... PROPERTIES (...) FROM KAFKA (...)。
    return f"""
CREATE ROUTINE LOAD thor_analytics.{name} ON {table}
COLUMNS({columns}, {extra_columns}),
WHERE {where}
PROPERTIES (
    "desired_concurrent_number" = "1",
    "format" = "json",
    "jsonpaths" = "[{jsonpaths}]",
    "strip_outer_array" = "false",
    "max_batch_interval" = "5",
    "max_error_number" = "1000"
)
FROM KAFKA (
    "kafka_broker_list" = "{KAFKA_BROKER_LIST}",
    "kafka_topic" = "run-events-json",
    "property.group.id" = "{group_id}",
    "property.kafka_default_offsets" = "OFFSET_BEGINNING"
);
""".strip()


# 实测坑：routine load 的 WHERE 只能引用**目标表的真实列**，不能引用
# COLUMNS(...) 里的原始抽取别名——即便那个别名之后被 `目标列=别名` 映射
# 用掉了。fact_tool_calls 侥幸能直接 `WHERE event_type IN (...)` 是因为它
# 目标表本来就有一列真名叫 event_type；其余四张表目标列另有其名（status/
# 无/无/无），所以都新增了 source_event_type 列专门承接原始 event_type，
# 供 WHERE 引用（见 ddl/002_fact_tables.sql 同名注释，记入 ADR-02）。
JOBS: dict[str, str] = {
    "rl_fact_agent_runs": _run_events_job(
        "rl_fact_agent_runs", "fact_agent_runs",
        where="source_event_type in ('run.completed','run.failed')",
        extra_columns=(
            "status = event_type, "
            "source_event_type = event_type, "
            "event_ts = from_unixtime(ts_ms/1000), "
            "dt = from_unixtime(ts_ms/1000, '%Y-%m-%d'), "
            "loaded_at = now()"
        ),
        group_id="doris_rl_fact_agent_runs"),
    "rl_fact_model_calls": _run_events_job(
        "rl_fact_model_calls", "fact_model_calls",
        where="source_event_type = 'model.call'",
        extra_columns=(
            "model_name = get_json_string(payload, '$.model'), "
            "success = CASE WHEN get_json_string(payload, '$.error') "
            "IS NOT NULL THEN FALSE ELSE NULL END, "
            "source_event_type = event_type, "
            "event_ts = from_unixtime(ts_ms/1000), "
            "dt = from_unixtime(ts_ms/1000, '%Y-%m-%d'), "
            "loaded_at = now()"
        ),
        group_id="doris_rl_fact_model_calls"),
    "rl_fact_tool_calls": _run_events_job(
        "rl_fact_tool_calls", "fact_tool_calls",
        where="event_type in ('tool.call','tool.result','tool.blocked')",
        extra_columns=(
            "tool_name = get_json_string(payload, '$.tool_name'), "
            "event_ts = from_unixtime(ts_ms/1000), "
            "dt = from_unixtime(ts_ms/1000, '%Y-%m-%d'), "
            "loaded_at = now()"
        ),
        group_id="doris_rl_fact_tool_calls"),
    "rl_fact_retrievals": _run_events_job(
        "rl_fact_retrievals", "fact_retrievals",
        where="source_event_type like 'retrieval.%'",
        extra_columns=(
            "source = get_json_string(payload, '$.source'), "
            "result_count = cast(get_json_string(payload, '$.result_count') as INT), "
            "top_score = cast(get_json_string(payload, '$.top_score') as DOUBLE), "
            "source_event_type = event_type, "
            "event_ts = from_unixtime(ts_ms/1000), "
            "dt = from_unixtime(ts_ms/1000, '%Y-%m-%d'), "
            "loaded_at = now()"
        ),
        group_id="doris_rl_fact_retrievals"),
    "rl_fact_handoffs": _run_events_job(
        "rl_fact_handoffs", "fact_handoffs",
        where="source_event_type = 'agent.handoff'",
        extra_columns=(
            "from_agent = get_json_string(payload, '$.from_agent'), "
            "to_agent = get_json_string(payload, '$.to_agent'), "
            "reason = get_json_string(payload, '$.reason'), "
            "source_event_type = event_type, "
            "event_ts = from_unixtime(ts_ms/1000), "
            "dt = from_unixtime(ts_ms/1000, '%Y-%m-%d'), "
            "loaded_at = now()"
        ),
        group_id="doris_rl_fact_handoffs"),

    # ---------------------------------------------------------- domain-events
    # Avro + Confluent Schema Registry，直接读生产实际会用的同一个 topic/
    # schema（DOMAIN_EVENT_V1，eventbus/schemas.py）。occurred_at 原样透传
    # 字符串（不同 producer 的时间格式可能不完全一致，str_to_date 解析失败
    # 只会让该列落 NULL，不影响整行——occurred_at 在 DDL 里是可空列）；
    # dt 分区列改用 load 时刻的日期（CURRENT_DATE()），不依赖字符串解析，
    # 这张表定位是"原始事件落地层"，用摄取日期分区比用可能解析失败的业务
    # 时间更稳（见 ddl/002_fact_tables.sql fact_domain_events 注释）。
    # 消费 domain-events-json（桥接 topic，见 domain_events_bridge.py），
    # 不是原始 Avro topic——理由见本文件顶部模块 docstring。字段名对齐
    # avro_decode() 解出来的 dict key（= DOMAIN_EVENT_V1 record 字段名，
    # eventbus/schemas.py），JSON 序列化后字段名不变。
    "rl_fact_domain_events": f"""
CREATE ROUTINE LOAD thor_analytics.rl_fact_domain_events ON fact_domain_events
COLUMNS(event_id, schema_version, trace_id, aggregate_type, aggregate_id,
        tenant_id, event_type, occurred_at_raw, payload_json, env,
        occurred_at = str_to_date(occurred_at_raw, '%Y-%m-%dT%H:%i:%s'),
        dt = current_date(),
        loaded_at = now())
PROPERTIES (
    "desired_concurrent_number" = "1",
    "format" = "json",
    "jsonpaths" = "[\\"$.event_id\\",\\"$.schema_version\\",\\"$.trace_id\\",\\"$.aggregate_type\\",\\"$.aggregate_id\\",\\"$.tenant_id\\",\\"$.event_type\\",\\"$.occurred_at\\",\\"$.payload\\",\\"$.env\\"]",
    "strip_outer_array" = "false",
    "max_batch_interval" = "5",
    "max_error_number" = "1000"
)
FROM KAFKA (
    "kafka_broker_list" = "{KAFKA_BROKER_LIST}",
    "kafka_topic" = "domain-events-json",
    "property.group.id" = "doris_rl_fact_domain_events",
    "property.kafka_default_offsets" = "OFFSET_BEGINNING"
);
""".strip(),

    # ---------------------------------------------------------- risk-metrics
    # 直接消费既有 ``risk-metrics`` topic（本来就是 JSON，见本文件模块
    # docstring 第 3 节）——不新开桥接 topic。temp 列名故意跟目标列错开
    # （window_start_ms/window_end_ms/dims_raw），因为目标列 window_start/
    # window_end 是 DATETIME（需要 from_unixtime 转换）、dims_json 需要
    # 从源字段 dims 改名，直接同名会被"目标列=源列"的映射规则覆盖成不做
    # 转换（同 run-events 系 ts_ms→event_ts 的既有处理手法）。tenant_id/
    # metric/value 三列源列/目标列同名、无需转换，直接原样列在 COLUMNS 里。
    "rl_fact_risk_metrics": f"""
CREATE ROUTINE LOAD thor_analytics.rl_fact_risk_metrics ON fact_risk_metrics
COLUMNS(tenant_id, window_start_ms, window_end_ms, metric, value, dims_raw,
        dt = from_unixtime(window_start_ms/1000, '%Y-%m-%d'),
        window_start = from_unixtime(window_start_ms/1000),
        window_end = from_unixtime(window_end_ms/1000),
        dims_json = dims_raw,
        loaded_at = now())
PROPERTIES (
    "desired_concurrent_number" = "1",
    "format" = "json",
    "jsonpaths" = "[\\"$.tenant_id\\",\\"$.window_start\\",\\"$.window_end\\",\\"$.metric\\",\\"$.value\\",\\"$.dims\\"]",
    "strip_outer_array" = "false",
    "max_batch_interval" = "5",
    "max_error_number" = "1000"
)
FROM KAFKA (
    "kafka_broker_list" = "{KAFKA_BROKER_LIST}",
    "kafka_topic" = "risk-metrics",
    "property.group.id" = "doris_rl_fact_risk_metrics",
    "property.kafka_default_offsets" = "OFFSET_BEGINNING"
);
""".strip(),
}


def create_job(name: str, *, verbose: bool = True) -> None:
    sql = JOBS[name]
    conn = doris_client.connect()
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
        conn.commit()
        if verbose:
            print(f"[routine_load] created: {name}")
    finally:
        conn.close()


def create_all(*, verbose: bool = True) -> list[str]:
    created = []
    conn = doris_client.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW ROUTINE LOAD")
            existing = {row["Name"] for row in cur.fetchall()}
        for name, sql in JOBS.items():
            if name in existing:
                if verbose:
                    print(f"[routine_load] skip (already exists): {name}")
                continue
            with conn.cursor() as cur:
                cur.execute(sql)
            conn.commit()
            created.append(name)
            if verbose:
                print(f"[routine_load] created: {name}")
    finally:
        conn.close()
    return created


def status() -> list[dict]:
    conn = doris_client.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW ROUTINE LOAD")
            return list(cur.fetchall())
    finally:
        conn.close()


def status_all() -> list[dict]:
    """获取所有 routine load 的状态（包括 CANCELLED）。

    SHOW ALL ROUTINE LOAD 会列出同名 job 的历史记录（旧 CANCELLED/STOPPED
    + 新 RUNNING），需要去重：按 Name 分组，只取每个名字最新的一条记录
    （按 CreateTime 最大者）。

    去重规则必须处理（2026-08-17 踩到过）：表被 DROP 后重建，旧 CANCELLED
    记录和新 RUNNING 记录会同时存在。监控若不去重，会把已重建 job 的旧尸体
    当成故障。

    返回格式同 status()，但包含全部状态（RUNNING/NEED_SCHEDULE/CANCELLED/
    PAUSED/STOPPED）。
    """
    conn = doris_client.connect()
    try:
        with conn.cursor() as cur:
            cur.execute("SHOW ALL ROUTINE LOAD")
            all_rows = list(cur.fetchall())

        # 按 Name 分组，只保留每个 name 最新的一条记录（按 CreateTime 最大）
        grouped: dict[str, dict] = {}
        for row in all_rows:
            name = row.get("Name")
            if not name:
                continue
            if name not in grouped:
                grouped[name] = row
            else:
                # 比较 CreateTime，保留较新的
                existing_time = grouped[name].get("CreateTime")
                new_time = row.get("CreateTime")
                if new_time and (not existing_time or new_time > existing_time):
                    grouped[name] = row

        return list(grouped.values())
    finally:
        conn.close()


def stop_job(name: str) -> None:
    conn = doris_client.connect()
    try:
        with conn.cursor() as cur:
            cur.execute(f"STOP ROUTINE LOAD FOR thor_analytics.{name}")
        conn.commit()
    finally:
        conn.close()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--create", action="store_true",
                        help="创建全部尚未存在的 routine load job")
    parser.add_argument("--status", action="store_true",
                        help="打印 SHOW ROUTINE LOAD 结果")
    parser.add_argument("--stop", metavar="JOB_NAME",
                        help="停止指定 job")
    args = parser.parse_args()

    if not doris_client.ping():
        print(f"[routine_load] FATAL: Doris FE not reachable at "
              f"{doris_client.DORIS_HOST}:{doris_client.DORIS_QUERY_PORT}",
              file=sys.stderr)
        sys.exit(1)

    if args.stop:
        stop_job(args.stop)
        print(f"[routine_load] stopped: {args.stop}")
        return

    if args.create:
        created = create_all()
        print(f"[routine_load] {len(created)} job(s) created")

    if args.status or not (args.create or args.stop):
        rows = status()
        print(f"[routine_load] {len(rows)} job(s):")
        for r in rows:
            print(f"  - {r.get('Name')}: state={r.get('State')} "
                  f"statistic={r.get('Statistic')}")


if __name__ == "__main__":
    main()
