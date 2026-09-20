# ADR-24 · 事件总线统一

日期：2026-08-17 · 状态：**已定案（2026-08-17 审查通过）**——审查方式如实说明：逐篇核对了承重断言与代码/真机实况，**不是逐句校对**；审查中改正了失实处（详见各自正文的更正段与提交记录）
上游：`docs/phase3/plan.md` §16（ADR 清单第 24 条"ADR Event Bus
Unification（补充）"，批次 3A，预置建议"outbox 加 Kafka sink；Redis 保
留 SSE；Authority 不变"）· `docs/phase3/batch3A-plan.md` §3.3（"PG
outbox 表仍是唯一事实源（ADR-24）；Kafka 是传输，不是 Authority——双写
≠ Authority Redundancy"）· `backend/app/eventbus/bus.py`/`schemas.py`
（run-events / domain-events 两条流的编解码）·
`backend/analytics/ingest/domain_events_bridge.py`/`routine_load.py`
（domain-events 摄取偏离与 risk-metrics 实况）·
`backend/app/eventbus/domain_events_shadow.py`（影子对比机制）·
`backend/flink/risk_job.py`（risk-metrics 序列化形态实证）

## 决策

**run 事件流**（Agent Runtime 运行时事件，Kafka `run-events` topic，
Avro `RUN_EVENT` v1→v2→v3 演进）与**domain 事件流**（ERP 领域事件，PG
outbox 双写 Kafka `domain-events` topic）**两条流并存，不合一**。PG
`ErpOutboxEvent` 表仍是 domain events 的唯一事实源（Authority），Kafka
只是传输层——`DOMAIN_EVENTS_KAFKA_ENABLED` 打开后是"双写"，不是把
Authority 从 PG 挪到 Kafka。下游（Doris routine load / 结算）在两周影
子对比（`domain_events_shadow.py`）验证 Kafka 侧记录与 outbox 表一致之
前，不切换为以 Kafka 为准。相关旗标（`DOMAIN_EVENTS_KAFKA_ENABLED`/
`DOMAIN_EVENTS_BRIDGE_ENABLED`/`DOMAIN_EVENTS_SHADOW_REPORT_ENABLED`）
当前**全部默认关闭**，尚未在生产打开。

## 背景

- `plan.md:497`："24 | ADR Event Bus Unification（补充）| 3A | outbox
  加 Kafka sink；Redis 保留 SSE；Authority 不变"。
- `batch3A-plan.md:201`："**PG outbox 表仍是唯一事实源**（ADR-24）；
  Kafka 是传输，不是 Authority——双写 ≠ Authority Redundancy。"
- run-events 流独立于本次三期决策已存在（二期即有），本次三期继续演进
  其 Avro schema：v1→v2（补
  `workspace_id`/`agent_name`/`cost_usd`/`trace_id`）→v3（三期
  3A0-3，`env`/四元版本号/`tokens_in`/`tokens_out`/`latency_ms`，
  `schemas.py:8-31`），冻结日期 2026-08-17（`schemas.py:8` 注释提及
  "ADR-23"，该 ADR 文件本次未见于 `docs/phase3/adr/` 目录，**未验
  证**其是否已单独定稿，本 ADR 不对 ADR-23 的状态做断言）。
- domain-events 是三期新增的第二条流：`services/shop_erp/events.py`
  的 outbox 发布循环（`publish_pending_events`）在
  `DOMAIN_EVENTS_KAFKA_ENABLED=true` 时，对已成功发布到 Redis 的事件
  额外做一次独立 try/except 的 Kafka sink（`events.py:118-132`）——
  Kafka 失败不影响 Redis 主路径的成功判定，`kafka_published_at` 是独
  立重试位点。

## 理由

**为什么两条流不合一**：run 事件（Agent Runtime 运行时事件，主键维度
是 `run_id`/`seq`）与 domain 事件（ERP 领域事件，主键维度是
`aggregate_type`/`aggregate_id`）是完全不同的聚合语义，各自的下游消费
者（run-events 侧是 audit/risk/Doris fact 表；domain-events 侧是
audit 幂等/Doris ods 摄取/结算）也不同。Kafka topic 级配置本身也不同：
`run-events` 保留 7 天，`domain-events` 保留 30 天（"领域事件是业务事
实，补采代价比运行时事件更高"，`kafka_client.py:14-40`）。合并成同一
个 topic/schema 会让语义、保留策略完全不同的两类事件互相牵制。

**为什么 domain-events 需要一条 Avro→JSON 桥接、而 risk-metrics 不
需要（现状实证，`routine_load.py` 模块 docstring第 2/3 节）**：

Doris routine load 只原生支持 CSV/JSON，不支持 Avro/Protobuf（需要额
外部署"Doris Kafka Connector"，本次未部署）。实测直接对
`domain-events`（Confluent wire format Avro）建 routine load，报
`confluent.schema.registry.url is invalid property`——不是参数名配错
了，是这个能力在纯 routine load 里根本不存在
（`domain_events_bridge.py:1-11`）。run-events 系事实表能绕开这个问题
是因为它们消费的是 `run-events-json`（event-relay 在
`RELAY_MIRROR_JSON=true` 时已经把 run-events 镜像成的纯 JSON topic，
是既有基础设施）；domain-events 没有对应的 JSON 镜像通道，造一个需要
碰 `eventbus/relay_consumer.py`，相关任务边界不许碰 `eventbus/`——因
此在 `analytics/` 包内新增 `domain_events_bridge.py`，消费
`domain-events`（Avro）、用生产环境同一份解码代码
（`app.eventbus.avro_serde.avro_decode`，只读引用）解出真实 dict，转
发到新 topic `domain-events-json`，Doris 侧对该 topic 建 JSON 格式
routine load（`routine_load.py:180-213`）。

**risk-metrics 的实况（必须如实记录，任务书原前提与此不符，以下以代码
证据为准）**：`eventbus/schemas.py:132` 的
`SUBJECTS["risk-metrics-value"] = RISK_METRIC_V1` **只是 schema
registry 里的一条声明性契约，`risk-metrics` topic 实际落 Kafka 的序列
化形态是纯 JSON，不是 Confluent Avro wire format**。三条独立证据（均
见 `backend/flink/risk_job.py:1-18` 与
`routine_load.py:23-36`/`test_flink_metrics_sink.py:161-189`）：

1. 生产者侧：`backend/flink/risk_job.py` 的 `KafkaSink` 用
   `SimpleStringSchema` + `json.dumps` 写，不是 `avro_encode()`。
2. 消费者侧：`app/eventbus/risk_consumer.py:86` 直接
   `json.loads(m.value)` 消费——如果这个 topic 真是 Confluent Avro wire
   format，这行代码每条消息都会抛异常。
3. 运行时证据：`risk_consumer.py` 是 docker-compose 里跑着的生产服务
   （`risk-consumer`），持续消费而未报错，本身就是"topic 实际是
   JSON"的运行时证据。

全仓没有任何生产者真的对 `risk-metrics-value` 这个 subject 调用过
`avro_encode()`。因此 `rl_fact_risk_metrics` 直接对现有 `risk-metrics`
topic 按 `format=json` 建 routine load（`routine_load.py:223-245`），
不像 domain-events 那样需要先经一个桥接 topic 转码——两者表面同构
（"Doris 不支持 Avro，所以要转 JSON"），但 risk-metrics 从一开始就不
是 Avro，不存在"转"的必要。`test_flink_metrics_sink.py:161-189` 的回
归测试断言了这条纪律（"risk-metrics 落 Kafka 必须保持纯 JSON，不能悄
悄变成"、"不经过任何桥接 topic"）。

**影子对比机制**（`domain_events_shadow.py`）：`compare_domain_events_
shadow()` 核对 PG outbox 表（唯一事实源）与 Kafka `domain-events` 侧
消费到的记录——按 `event_type`/`tenant_id`/`aggregate_type`/
`aggregate_id` 四个标量字段 + payload 逐条核对（`SAMPLE_FIELDS`，
`domain_events_shadow.py:56-58`）。`fetch_shadow_candidates()` 只选
`status='published'` 且 `kafka_published_at` 非空的 outbox 行——避免
把"还没轮到 Kafka 的行"误判为"缺失"（`domain_events_shadow.py:159-
181`）。消费组 `domain-events-shadow` 独立于 `domain-events-bridge`/
`event-archiver`，三者互不共享位点，各自独立重放原始 `domain-events`
topic（不是桥接后的 `domain-events-json`——影子对比要核对的是"生产者
真正发到 Kafka 的东西"，用桥接产物会把"桥接是否正确"和"双写是否正
确"两个问题混在一起，`domain_events_shadow.py:184-192`）。报告按天累
积落 `docs/phase3/evidence/domain-events-shadow-{date}.md`
（`_write_evidence_report`，`domain_events_shadow.py:279-303`）。

**旗标切换路径（依赖顺序）**：

1. `DOMAIN_EVENTS_KAFKA_ENABLED`（outbox 双写 Kafka sink 开关，默认
   `False`）——不开则 domain-events topic 无源可消费。
2. `DOMAIN_EVENTS_BRIDGE_ENABLED`（domain-events→domain-events-json
   常驻桥接，默认 `False`，依赖①先开），且 Doris 侧
   `rl_fact_domain_events` routine load 已指向 `domain-events-json`
   才有意义打开（`config.py:398-404`）。
3. `DOMAIN_EVENTS_SHADOW_REPORT_ENABLED`（影子对比调度，默认
   `False`，依赖①先开才有真实双写流量可比对，`config.py:406-410`）。

三者都还没有在生产打开（`config.py` 里全部默认值均为 `False`）。

## 备选方案与否决理由

- **把 domain events 直接塞进 run-events 同一个 Kafka topic/schema**：
  否决。二者聚合维度完全不同（`run_id`/`seq` vs
  `aggregate_type`/`aggregate_id`），下游消费者也不同（audit/risk vs
  Doris routine load/结算），retention 策略不同（7d vs 30d，
  `kafka_client.py:14-40`），混进同一个 topic/schema 会让互不相关的语
  义与消费者互相牵制。
- **把 Kafka 作为 domain events 的 Authority（取代 PG outbox）**：否
  决。`batch3A-plan.md:201` 明确"PG outbox 表仍是唯一事实源；双写 ≠
  Authority Redundancy"，Kafka 只是传输层，即便双写全部打开也不改变
  这个定位。
- **Doris 直接部署 Kafka Connector 消费 domain-events 原始 Avro
  topic**：未部署，超出当前单机验证的合理范围，改用应用层桥接
  （`domain_events_bridge.py`）绕开，见「理由」一节的实测报错。
- **给 risk-metrics 也补一层桥接 topic（"risk-metrics-json"），对齐
  domain-events 的处理方式**：否决（`routine_load.py:30-36`）——
  risk-metrics 从一开始落 Kafka 就是纯 JSON，不存在"Avro 需要转
  JSON"的前提，硬套同一套桥接方案是解决一个不存在的问题。
- **把 risk-metrics 改造成真正的 Avro（既然 schema 已经声明）**：本次
  未选择、也未评估否决理由，纯粹是现状未做——是否要把"声明了但没人
  用"的 `RISK_METRIC_V1` 落实成真实序列化格式，是另一个独立的决策，
  留在「未决问题」。

## 后果与限制

- `domain-events-bridge` 依赖 `DOMAIN_EVENTS_KAFKA_ENABLED` 先开，否
  则 `domain-events` topic 无源可消费，`bridge_loop()` 会一直原地空
  转（`domain_events_bridge.py:26-48`）。
- 影子期机制本身已交付并可运行（本 ADR 撰写时仓库内已有真机验证证据
  `docs/phase3/evidence/domain-events-shadow-2026-08-17.md`，含 4 个
  窗口、2 次标记 `[DRIFT]`），但"两周墙钟对比"这个交付承诺**尚未兑
  现**——真正跑满两周需要该 job 在生产/staging 持续挂着两周
  （`domain_events_shadow.py:10-14`），首次真机验证只覆盖几分钟窗口。
  上述证据文件中的两次 `DRIFT`（一次 `missing_in_outbox` 4 条、一次
  `missing_in_kafka` 3 条）与窗口口径的时钟错位有关（见下「未决问
  题」），**不能直接读成"双写机制丢事件"**——本 ADR 不对这两次
  DRIFT 的根因下结论，只如实记录现象。
- outbox 发布循环的 Kafka sink 是独立 try/except（`events.py:118-
  132`），Kafka 抖动不会把一条已成功发布到 Redis 的事件误判为需要退
  避重试的 Redis 失败；但反过来看，这也意味着 Kafka 侧失败只体现在
  `kafka_published_at` 留空 + 一条 warning 日志，不会阻塞主流程，需要
  专门监控这个字段才能发现 Kafka sink 持续失败。

## 未决问题

1. **两周墙钟影子对比尚未跑满**——需要 `DOMAIN_EVENTS_KAFKA_ENABLED`
   在生产/staging 持续打开两周，本次交付的是"机制"（job 能被打开、按
   周期真的跑、真的落报告），不是伪造两周跨度的报告
   （`domain_events_shadow.py:10-14`）。下游（Doris/结算）何时切换为
   以 Kafka 为准，取决于这两周的对比结果，本 ADR 不能替代那次评审。
2. **影子对比窗口口径的已知局限**：`fetch_shadow_candidates` 按
   outbox 表的 `kafka_published_at` 时间戳圈定窗口；Kafka 侧则按
   `domain-events-shadow` 消费组的位点圈定窗口——两者是不同的时钟
   （DB 写入时间戳 vs Kafka 消费进度），不保证严格对应同一批事件
   （`domain_events_shadow.py:16-21`）。对"发现系统性丢失/不一致"这
   种审计用途这个粒度够用，不是逐事件级别的实时比对保证——上述证据
   文件里的 `DRIFT` 记录很可能是这个局限的体现，本 ADR 不下确定结
   论。
3. **`risk-metrics` 的 `RISK_METRIC_V1` schema 声明了但从未被使用**：
   是否要清理这个"声明了但不用"的状态（删掉 `SUBJECTS` 里的注册，还
   是保留作为未来迁移的文档），本 ADR 不拍板。
4. **`domain-events-bridge` 是 API 进程内 asyncio 后台任务，不是独立
   compose service**，与 `audit-writer`/`risk-consumer` 的部署形态不
   对称（`domain_events_bridge.py:9-22`）——是相关任务边界约束（不许
   新增 compose service、不许碰 `eventbus/`）下的产物，不是刻意的架
   构选择。如果之后要拆成独立服务，需要专门批次补 compose service。
5. **ADR-23（事件 schema v3 冻结）的定案状态未验证**——`schemas.py`
   注释提及"ADR-23"，但 `docs/phase3/adr/` 目录本次撰写时尚无该文
   件，本 ADR 不对其状态做断言。
