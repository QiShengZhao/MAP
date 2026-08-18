# ADR-23 · 事件 Schema v3（RUN_EVENT_V3 / DOMAIN_EVENT_V1）

日期：2026-08-17 · 状态：**已定案（2026-08-17 审查通过）**——审查方式如实说明：逐篇核对了承重断言与代码/真机实况，**不是逐句校对**；审查中改正了失实处（详见各自正文的更正段与提交记录）
上游：`docs/phase3/parallel-plan.md` §5 H1（冻结契约定义，「W0 末」冻结）·
`docs/phase3/batch3A-plan.md`（3A0-3 任务行）· `docs/phase3/plan.md` ADR 清
单第 23 条

## 决策

**`RUN_EVENT` 从 v2 演进到 v3，只追加带默认值字段，不改已有字段类型/语
义、不删字段（BACKWARD 兼容）；新增字段是否真的序列化进事件，由
`EVENT_SCHEMA_V3_ENABLED`（默认 False）灰度控制；`DOMAIN_EVENT_V1` 是与
v3 同批新增的独立 Avro schema，`event_id` 字段必填，作为下游去重/幂等的
唯一键。**

- Schema 定义：`backend/app/eventbus/schemas.py`。`RUN_EVENT_V1`（第
  49-60 行，7 个必填字段）→ `RUN_EVENT_V2`（第 62-70 行，追加 4 个
  nullable 字段）→ `RUN_EVENT_V3`（第 74-87 行，在 v2 基础上追加 9 个带
  default 的字段）。
- v3 新增字段（schemas.py 第 76-86 行）：`env`（string, default `"prod"`）、
  四个版本字段 `agent_version`/`playbook_version`/`prompt_version`/
  `workflow_version`（均 string, default `""`）、`tool_version`（string,
  default `""`）、`tokens_in`/`tokens_out`/`latency_ms`（均 long, default
  `0`）。**v3 不重复声明 `cost_usd`**——v2 已有一个同名字段
  （`["null","double"]`, default `None`），Avro record 里两个同名字段会
  被 `fastavro` 静默接受解析，但写入/读出会退化成"最后一个字段的值覆盖
  前一个"（schemas.py 第 22-31 行有实测描述："`schemaless_writer` 配一个
  双 `cost_usd` 字段的 schema，往返读出的仍是单值，语义上等于其中一个字
  段的写入被悄悄吞掉"）——v3 复用 v2 的 `cost_usd` 字段承载 step 级成本，
  类型仍保留 nullable（收紧成非 null 本身就是不兼容变更，不能做）。
- 灰度开关：`settings.EVENT_SCHEMA_V3_ENABLED`（`backend/app/config.py:349`），
  **默认 `False`**。`build_run_event()`（`backend/app/eventbus/bus.py:20-84`）
  在 flag 关闭时直接返回不含 v3 字段的 dict（第 43-44 行），与升级前逐字
  节等价；flag 开启后才补齐 v3 字段，且把 `cost_usd` 的默认语义从
  `None`（v2 未填状态）改写成 `0.0`（bus.py 第 65-69 行），调用方显式传值
  时仍以调用方为准。灰度路径是"部署层显式开关"，不是代码内的自动升级——
  `config.py` 第 345-348 行注释："staging 先行验证 audit-writer/relay/
  Flink 不因新字段重启故障，prod 由部署层开"。
- `DOMAIN_EVENT_V1`（schemas.py 第 110-124 行）：字段对齐
  `services/shop_erp/events.py::build_envelope()` 的信封（`id`/
  `type`/`ts` 分别映射到 `event_id`/`event_type`/`occurred_at`），
  `payload` 序列化为 JSON string，新增 `env`（default `"prod"`）。
  `event_id` **必填、不兜底成空串**：`bus.build_domain_event()`
  （bus.py 第 87-117 行）在信封缺 `id` 时直接 `raise ValueError`（bus.py
  第 100-102 行）——理由是下游三个消费场景（audit 幂等、Doris routine
  load 去重、结算消费）都要靠事件级唯一键去重，`(aggregate_id,
  event_type, occurred_at)` 这个组合键在同聚合同秒多事件时会撞，撑不住去
  重语义（schemas.py 第 106-109 行；bus.py 第 91-93 行）。
- `model.call` 类型事件走 payload→v3 顶层列提升（`_PAYLOAD_PROMOTED_TYPES
  = {"model.call"}`，bus.py 第 17 行）：`build_run_event` 在调用方未显式
  传 `tokens_in`/`tokens_out`/`latency_ms`/`cost_usd` 时，从 `payload` 里
  兜底取值填进 v3 顶层列（bus.py 第 71-83 行）。原因写在代码注释里（bus.py
  第 72-75 行）：「H1 意图守护（3A5 验收裁定，2026-08-17）：`Runner.emit`
  的调用约定被全仓测试桩钉死为 3 参数，成本四元组只能随 payload 走——在契
  约层把 `model.call` 的 payload 数值提升到 v3 顶层列，`fact_model_calls`
  摄取才不必解析 payload JSON」。只有 `model.call` 一个类型被提升，不是所
  有事件类型都做同样的提升——因为这个提升是为了绕开一个具体的、只影响
  `model.call` 调用点的调用约定限制（`Runner.emit` 三参数签名），不是通用
  的"payload 数据都该提到顶层"设计原则；其它事件类型没有遇到同样的调用
  约定限制，就没有对应的提升逻辑。

## 背景

`parallel-plan.md` §5 H1 把「事件 schema v3（RUN_EVENT_V3 /
DOMAIN_EVENT_V1，含转-1 saga 结果事件）」列为跨泳道冻结契约，生产方 D、消
费方"全部"，冻结时点"W0 末"，冻结物"Schema Registry subject +
`eventbus/schemas.py`"（parallel-plan.md 第 122 行）。schemas.py 模块顶部
docstring（第 1-4 行）把这条纪律写成本仓事件总线唯一的演进规则："v2/v3
仅追加带默认值字段，绝不改已有字段的类型/语义、绝不删字段"，并注明 Schema
Registry 的 BACKWARD 兼容模式也是照这条纪律配的。

v2→v3 的动机（schemas.py 第 8-13 行）：三期 Doris 全部事实表都靠这批列才
能落地——`env` 把 sim/prod 流量分区，四元版本号
（agent/playbook/prompt/workflow_version）+ `tool_version` 把一条 run 事
件钉死在"当时跑的是哪个版本"上，`tokens_in`/`tokens_out`/`latency_ms` 是
step 级性能与用量口径。版本字段未填时落空串、不阻断——"留给 metric 报
警，不留给异常路径（3A5-1 补齐生产者传参前的过渡态）"（schemas.py 第
43-44 行）。

## 理由

### 1. BACKWARD 演进纪律：只追加、不改、不删

这是本仓事件总线唯一的演进规则（schemas.py 第 1-4 行），理由是消费者（审
计/风控/Doris 摄取等）解码时按 Schema Registry 里注册的 schema 走，追加
带默认值字段对老消费者无感，删字段/改类型则会让老消费者的解码假设失效。
`avro_serde.SchemaRegistryClient` 提供 `set_compatibility(subject,
level="BACKWARD")` 方法（`backend/app/eventbus/avro_serde.py` 第 53-54
行），`settings.SCHEMA_COMPAT_MODE` 默认值也是 `"BACKWARD"`
（config.py:204）。**但需要如实记录一个实况（已验证）**：全仓搜索
`SCHEMA_COMPAT_MODE` 与 `set_compatibility(` 的引用，除各自的声明处外，
没有任何代码路径实际读取这个 setting 或调用这个方法——`set_compatibility`
是死代码，`SCHEMA_COMPAT_MODE` 是未被消费的配置项。查询本机活的 Schema
Registry（`map-schema-registry-1`，2026-08-17）：`GET /config` 返回
`{"compatibilityLevel":"BACKWARD"}`，但这是 Schema Registry 自身的默认
值，不是本仓代码主动配置的结果（因为配置代码从未被调用）。结论：BACKWARD
演进约束目前是**代码作者纪律/schema 编写惯例**（体现在 schemas.py 的追加
式写法本身），不是由本仓库代码主动向 Schema Registry 下发并强制生效的运
行时约束——这与"只追加不删改"这条规则被遵守的事实（v1→v2→v3 的实际写法
确实只追加）是两件事：前者是"有没有代码强制"，后者是"人有没有照做"，目前
只有后者成立。

### 2. 灰度默认关闭，且事件序列化本身默认不是 Avro

`EVENT_SCHEMA_V3_ENABLED` 默认 `False`（config.py:349），`EVENT_BUS` 默认
`"redis"`（config.py:198），`EVENT_SERIALIZATION` 默认 `"json"`
（config.py:202）。三者叠加意味着：在不做任何配置覆盖的默认部署形态下，
run 事件走 Redis pub/sub（`bus.py` 第 131-140 行 `_publish_redis`），完全
不经过 Avro 编码路径，`RUN_EVENT_V2`/`RUN_EVENT_V3` 这两个 Avro schema 定
义在默认运行时里根本不会被使用。已验证（2026-08-17，查询本机
`map-schema-registry-1`）：`GET /subjects` 只返回
`["domain-events-value"]`，`run-events-value` 这个 subject **从未被注册
过**——与"默认 json+redis，Avro 路径需要显式开启"这一结论互相印证。这不
是本次任务发现的代码缺陷，是当前部署形态的真实状态：v3 是"契约已冻结、
代码已实现、默认关闭、需要显式在部署层打开"的灰度中特性。

### 3. `DOMAIN_EVENT_V1` 已有真实（非默认）双写验证痕迹

与 `RUN_EVENT` 走灰度 flag 不同,`DOMAIN_EVENT_V1` 的双写路径在
`services/shop_erp/events.py::_publish_domain_event_to_kafka`（第 175-194
行）里**无条件**调用 `avro_encode`——一旦 `settings.
DOMAIN_EVENTS_KAFKA_ENABLED`（config.py 第 360 行，默认 `False`）被打
开，domain 事件发布到 Kafka 就必然是 Avro 编码,不像 `RUN_EVENT` 那样还要
另外看 `EVENT_SERIALIZATION`。已验证：本机 Schema Registry 里
`domain-events-value` 确实注册了一个版本（`GET
/subjects/domain-events-value/versions/latest`，`version:1, id:1`），且
其字段与 `schemas.py` 里 `DOMAIN_EVENT_V1` 的定义逐字段一致——这与
`DOMAIN_EVENTS_KAFKA_ENABLED`/`DOMAIN_EVENTS_SHADOW_REPORT_ENABLED` 均默
认关闭的事实合并起来看，说明这条 schema 是在某次真机验证（`DOMAIN_EVENTS_
KAFKA_ENABLED` 被临时打开，配合 3A1-3 影子对比机制
`domain_events_shadow.py` 的开发验证）中被注册进本机 Schema Registry
的，不是持续在跑的生产流量——**Schema Registry 里存在这条记录这件事本身,
只能证明"至少发生过一次真实的端到端编码+注册",不能证明"当前默认配置下
domain 事件正在被持续 Avro 化并消费"**，这个区分本 ADR 需要显式写清楚,
避免被误读成"domain 事件默认已经在生产走 Avro"。

### 4. `event_id` 必填的理由

`DOMAIN_EVENT_V1.event_id` 不像其它可选字段那样有兜底默认值，`build_domain_event`
在信封缺 `id` 时直接 `raise ValueError`，不静默生成占位值（bus.py 第
99-102 行）。理由：`event_id` 是下游 audit 幂等、Doris 摄取去重、结算消
费三个场景共同依赖的唯一键；聚合维度组合键 `(aggregate_id, event_type,
occurred_at)` 在同一聚合同一秒发生多个事件时会撞（去重会漏判为同一事
件），撑不住去重语义（schemas.py 第 106-109 行）。这是"上一轮评审打回
补"的字段（任务书原话），代码里没有单独的 commit/评审记录佐证具体是哪一
轮评审要求，本 ADR 只能确认当前代码的行为如描述——**评审历史本身未验
证**，只复述代码当前强制这个约束的事实。

## 备选方案与否决理由

- **v3 给 `cost_usd` 单独开一个新字段（如 `cost_usd_v3`）而不是复用 v2 的
  `cost_usd`**——文档没有直接讨论这个候选方案，但从代码实测结论（同名双
  字段会导致读写覆盖，schemas.py 第 22-31 行）可以确认：即使真的新增一个
  改名字段，也不会重蹈"同名覆盖"的坑，但会带来新的问题——消费者需要同时
  兼容两个语义相同但字段名不同的成本列，且 v2 已上线消费者读的是
  `cost_usd`，新开字段不会被老消费者感知到，等于没有真正解决"v3 要给
  step 级成本一个位置"这个需求。实际选择是复用 v2 字段并接受"仍是
  nullable、不能收紧成非 null"的类型约束（收紧类型本身是不兼容变更，不能
  做），是在 BACKWARD 演进纪律下能做的选择,不是理想选择。
- **收紧 `cost_usd` 的类型为非 null `double`**——否决：union 类型收紧为
  单一类型属于不兼容变更，违反本仓库唯一的演进纪律（schemas.py 第
  29-31 行明确排除这个选项）。
- **全部事件类型都做 payload→顶层列提升**——否决：`model.call` 的提升是
  为了绕开一个具体的调用约定限制（`Runner.emit` 三参数签名钉死，H1 意图
  守护裁定），不是通用设计原则；给所有事件类型都做提升会让 `build_run_event`
  承担不必要的、与具体调用点耦合的解析逻辑，且大部分事件类型不需要这批
  数值字段。

## 后果与限制

- **BACKWARD 兼容目前靠人不靠机制**：见「理由」第 1 条，`set_compatibility`/
  `SCHEMA_COMPAT_MODE` 是死代码/未消费配置,本仓库没有代码路径主动向
  Schema Registry 下发兼容模式配置并以此拒绝不兼容的 schema 变更。当前的
  "只追加不删改"纪律完全依赖 schema 编写者遵守约定,Schema Registry 层面
  显示的 `BACKWARD` 是其自身默认值,不是本仓库主动加固的结果。
- **v3/DOMAIN_EVENT_V1 的 Avro 路径在默认配置下均不活跃**：`RUN_EVENT`
  默认走 json+redis，完全不触达 Avro；`DOMAIN_EVENT_V1` 的 Kafka 双写默认
  关闭。这意味着"事件 schema v3"这份契约当前主要是**已冻结、已实现、已
  单元测试覆盖**的状态，而不是"已经在生产持续验证"的状态——`run-events-value`
  这个 subject 甚至从未在本机 Schema Registry 注册过。
- **`model.call` 的顶层列提升是一次性的、绑定具体调用点限制的设计**：如
  果未来 `Runner.emit` 的调用约定改变（比如支持传更多参数），这条提升逻
  辑是否还需要保留没有代码层面的自动判断，需要人工重新评估。

## 未决问题

1. **BACKWARD 兼容约束是否需要真正落成 Schema Registry 侧强制**：目前
   `set_compatibility`/`SCHEMA_COMPAT_MODE` 是死代码，卡在"谁在什么时机
   调用它"没有归属方——不属于本次可改的文件范围。
2. **`RUN_EVENT_V3`/`EVENT_SCHEMA_V3_ENABLED` 何时在 prod 打开**：
   `config.py` 注释写明由部署层决定（"staging 先行验证...prod 由部署层
   开"），本次没有找到已经打开的证据（本机 Schema Registry 未注册
   `run-events-value`），具体时间表不在本 ADR 范围内。
3. **`event_id` 必填约束的"上一轮评审打回补"具体评审记录未定位**：代码行
   为本身已确认（bus.py 第 99-102 行），但对应的评审 commit/讨论记录本次
   未找到，标记为未验证，不影响约束本身的记录准确性。
