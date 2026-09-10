"""Avro Schema：BACKWARD 兼容演进。v2/v3 仅追加带默认值字段，绝不改已有字段的
类型/语义、绝不删字段——这是本仓事件总线唯一的演进纪律，Schema Registry 的
BACKWARD 兼容模式也是照这条纪律配的（见 avro_serde.SchemaRegistryClient）。

v1 → v2：补 workspace_id/agent_name/cost_usd/trace_id（均 nullable，default
None），对应二期把 Avro 事件接进审计/风控消费者的需要。

v2 → v3（三期 3A0-3，ADR-23，冻结日期 2026-08-17）：Doris 全部三期事实表都
靠这批列才能落地——env 用来把 sim/prod 流量分区，四元版本号
（agent/playbook/prompt/workflow_version）+ tool_version 用来把一条 run 事件
钉死在"当时跑的是哪个版本"上，tokens_in/out + latency_ms 是 step 级性能与
用量口径。字段清单：
    env               string  default "prod"
    agent_version     string  default ""
    playbook_version  string  default ""
    prompt_version    string  default ""
    workflow_version  string  default ""
    tool_version      string  default ""
    tokens_in         long    default 0
    tokens_out        long    default 0
    latency_ms        long    default 0
v3 **不**再声明 cost_usd——v2 已经有一个同名字段（["null","double"],
default None）。Avro record 内两个同名字段会被 fastavro 静默接受解析，但
写入/读出都退化成"最后一个字段的值覆盖前一个"，因为 Python dict 装不下两个
同 key：实测 schemaless_writer({"cost_usd": 1.5}) 配一个双 cost_usd 字段的
schema，往返读出的仍是单值，语义上等于其中一个字段的写入被悄悄吞掉——这正是
本仓最忌讳的"不报错、静默做错事"。因此 v3 复用 v2 的 cost_usd 字段承载
step 级成本；production 侧默认从 None 改为 0.0（由 build_run_event 在
EVENT_SCHEMA_V3_ENABLED=true 时兜底），字段类型仍保留 nullable 以维持与已
上线 v2 消费者的类型兼容（把 union 类型收紧成非 null 本身就是不兼容变更，
不能做）。

domain-events（DOMAIN_EVENT_V1，同一次 ADR-23）：复用
MAPstore/services/shop_erp/events.py::build_envelope() 的信封字段（event_id←id/
schema_version/trace_id/aggregate_type/aggregate_id/tenant_id/event_type/
occurred_at/payload），payload 与 outbox 一致仍是 JSON string；新增 env
（default "prod"）。event_id 必填——下游 audit 幂等/Doris 去重/结算消费都
要靠它，聚合维度组合键在同聚合同秒多事件时会撞。本次只注册 schema +
serde，不接发布链路（那是 3A1-2 的范围）。

env 枚举：生产者侧只接受 "prod"/"sim"（ENV_VALUES）；未知值 fail-loud（拒绝
构造事件），避免脏值静默混进 Doris 分区键。版本字段未填时落空串，不阻断——
留给 metric 报警，不留给异常路径（3A5-1 补齐生产者传参前的过渡态）。
"""

# 生产者侧合法 env 取值（Doris/Lake 按 env 分区，未知值不下沉，直接拒绝）。
ENV_VALUES = {"prod", "sim"}

RUN_EVENT_V1 = {
    "type": "record", "name": "RunEvent", "namespace": "agentplatform.events",
    "fields": [
        {"name": "event_id",   "type": "string"},
        {"name": "run_id",     "type": "string"},
        {"name": "tenant_id",  "type": "string"},
        {"name": "seq",        "type": "long"},
        {"name": "event_type", "type": "string"},
        {"name": "ts_ms",      "type": "long"},
        {"name": "payload",    "type": "string"},
    ],
}

RUN_EVENT_V2 = {
    **RUN_EVENT_V1,
    "fields": RUN_EVENT_V1["fields"] + [
        {"name": "workspace_id", "type": ["null", "string"], "default": None},
        {"name": "agent_name",   "type": ["null", "string"], "default": None},
        {"name": "cost_usd",     "type": ["null", "double"], "default": None},
        {"name": "trace_id",     "type": ["null", "string"], "default": None},
    ],
}

# v2 → v3：只追加带默认值字段（BACKWARD）。cost_usd 不重复声明，理由见本文件
# 顶部演进注释。
RUN_EVENT_V3 = {
    **RUN_EVENT_V2,
    "fields": RUN_EVENT_V2["fields"] + [
        {"name": "env",              "type": "string", "default": "prod"},
        {"name": "agent_version",    "type": "string", "default": ""},
        {"name": "playbook_version", "type": "string", "default": ""},
        {"name": "prompt_version",   "type": "string", "default": ""},
        {"name": "workflow_version", "type": "string", "default": ""},
        {"name": "tool_version",     "type": "string", "default": ""},
        {"name": "tokens_in",        "type": "long",   "default": 0},
        {"name": "tokens_out",       "type": "long",   "default": 0},
        {"name": "latency_ms",       "type": "long",   "default": 0},
    ],
}

RISK_METRIC_V1 = {
    "type": "record", "name": "RiskMetric", "namespace": "agentplatform.risk",
    "fields": [
        {"name": "tenant_id",    "type": "string"},
        {"name": "window_start", "type": "long"},
        {"name": "window_end",   "type": "long"},
        {"name": "metric",       "type": "string"},
        {"name": "value",        "type": "double"},
        {"name": "dims",         "type": {"type": "map", "values": "string"}, "default": {}},
    ],
}

# 新（3A0-3）：领域事件 Avro 化。字段对齐 MAPstore/services/shop_erp/events.py::
# build_envelope() 的信封（该函数的 "id"/"type"/"ts" 键分别落到本 schema 的
# event_id/event_type/occurred_at；payload 沿用信封口径，序列化为 JSON
# string）。只定义 schema + serde，不接发布链路（3A1-2）。
#
# event_id 必填（= outbox 行 id）：下游三个消费场景（audit 幂等、Doris
# routine load 去重、结算消费）都要靠事件级唯一键去重；聚合维度的组合键
# （aggregate_id, event_type, occurred_at）在同聚合同秒多事件时会撞，撑不住
# 去重语义。schema 尚未冻结前补进来是零成本，验收复核后定案。
DOMAIN_EVENT_V1 = {
    "type": "record", "name": "DomainEvent", "namespace": "agentplatform.domain",
    "fields": [
        {"name": "event_id",        "type": "string"},
        {"name": "schema_version",  "type": "int"},
        {"name": "trace_id",        "type": "string"},
        {"name": "aggregate_type",  "type": "string"},
        {"name": "aggregate_id",    "type": "string"},
        {"name": "tenant_id",       "type": "string"},
        {"name": "event_type",      "type": "string"},
        {"name": "occurred_at",     "type": "string"},
        {"name": "payload",         "type": "string"},
        {"name": "env",             "type": "string", "default": "prod"},
    ],
}

SUBJECTS = {
    # subject 仍是 run-events-value（BACKWARD 演进，不是新 subject）；映射到
    # v2 是本次改动**不变**的默认——生产者是否序列化出 v3 字段由
    # EVENT_SCHEMA_V3_ENABLED 控制并显式传 schema=RUN_EVENT_V3 给
    # avro_serde.avro_encode()，见 bus.py。
    "run-events-value":    RUN_EVENT_V2,
    "risk-metrics-value":  RISK_METRIC_V1,
    "domain-events-value": DOMAIN_EVENT_V1,
}
