-- 3A2-2 · 事实表（plan.md §7.1，14 张 + 本任务新增 1 张，见文末说明）。
--
-- Key 模型 / 分区 / 分桶严格照 plan.md §7.2：
--   · 高频追加、不可变、按序查询的事件/step 类一律 Duplicate Key
--   · 有业务主键、可能回补/修正的用 Unique Key（Doris MoW 语义）
--   · 唯一一类纯聚合事实（fact_cost）用 Aggregate Key，其余聚合交给 MV
--   · 全部按时间 Range 分区 + 动态分区自动建删；hash(tenant_id) 统一分桶
--   · replication_num=1（本机单 BE 起步，ADR-01）
--
-- Doris DDL 约束：Unique/Duplicate/Aggregate Key 声明的列必须是建表列表里
-- 最前面的列、且顺序一致——下面每张表的列顺序都已按此排列。
--
-- Retention 口径（plan.md §7.2「明细事实热 90 天；聚合/维度 2 年」，逐表
-- 归类到 dynamic_partition.start 的具体裁定见 ADR-02「Retention 落地」一
-- 节）：按天分区的事实表（run/step/model_call/tool_call/retrieval/
-- handoff/cost/failure 级明细）dynamic_partition.start=-90；按月分区的
-- 业务结论事实（outcome/evaluation/reward/feedback/experiment/
-- training_sample）dynamic_partition.start=-24（约 2 年）。
--
-- create_history_partition/history_partition_num 约定（3A6-3）：见
-- ddl/003_ods_tables.sql 顶部「3A6-3」一节的完整真机实测结论（语义、与
-- max_dynamic_partition_num 的关系、已有表的补挂路径），本文件下面每张
-- 表照抄同一套两行属性，不重复展开。

USE thor_analytics;

-- fact_agent_runs：run 级汇总。Unique(run_id)，来自 run-events 里的
-- run.completed/run.failed 聚合（routine load 侧按 event_type 过滤 +
-- 列映射，见 backend/analytics/ingest/routine_load.py）。
CREATE TABLE IF NOT EXISTS fact_agent_runs (
  run_id            VARCHAR(36)  NOT NULL,
  tenant_id         VARCHAR(36)  NOT NULL,
  -- dt 提到这里（紧跟其它 key 列）：Doris Merge-on-Write Unique Key 表要求
  -- 分区列必须是 key 列之一，且 key 列必须是建表列表里最前面、顺序一致的
  -- 一段——实测 CREATE TABLE 报错
  -- "Merge-on-Write table's partition column must be KEY column" 才发现
  -- （下面全部 Unique Key + 按 dt 分区的表都是同一处理，记入 ADR-02）。
  dt                DATE         NOT NULL COMMENT '分区键：DATE(event_ts)',
  env               VARCHAR(8)   COMMENT 'prod|sim',
  agent_name        VARCHAR(64),
  agent_version     VARCHAR(64),
  playbook_version  VARCHAR(64),
  prompt_version    VARCHAR(64),
  workflow_version  VARCHAR(64),
  status            VARCHAR(16)  COMMENT 'completed|failed',
  -- source_event_type：实测踩出来的必要列——Doris routine load 的 WHERE
  -- 子句只能引用**目标表的真实列**，不能引用 COLUMNS(...) 里的原始抽取
  -- 别名（哪怕那个别名之后被映射进了别的目标列）；不加这列，
  -- `WHERE event_type IN (...)` 建 job 直接报
  -- "Unknown column 'event_type' in 'table list' in FILTER clause"。
  source_event_type VARCHAR(24)  COMMENT '原始 event_type，供 routine load WHERE 过滤',
  tokens_in         BIGINT,
  tokens_out        BIGINT,
  cost_usd          DOUBLE,
  latency_ms        BIGINT,
  event_ts          DATETIME     COMMENT 'run.completed/failed 事件时间',
  loaded_at         DATETIME     COMMENT '本行落 Doris 的时间'
) ENGINE=OLAP
UNIQUE KEY(run_id, tenant_id, dt)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 8
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "DAY",
  "dynamic_partition.start" = "-90",
  "dynamic_partition.end" = "3",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "8",
  "dynamic_partition.replication_num" = "1"
);

-- fact_trajectory_steps：轨迹 step 明细。上游按 plan.md 原文是"Lake routine
-- load"（3A3/3A4 才建成的 Lake→Doris 管道），3A2 只建表结构；3A2-3 的
-- routine load 脚本额外挂了 run-events 直接摄取的兜底列映射，摄取端口在
-- 表结构不变的前提下可以随 3A3/3A4 切换上游，见 ADR-02。
CREATE TABLE IF NOT EXISTS fact_trajectory_steps (
  tenant_id     VARCHAR(36)  NOT NULL,
  run_id        VARCHAR(36)  NOT NULL,
  seq           BIGINT       NOT NULL,
  env           VARCHAR(8),
  step_type     VARCHAR(32)  COMMENT 'thought|plan|model_call|tool_call|tool_result|retrieval|observation|handoff|critique|reflection|replan',
  agent_name    VARCHAR(64),
  payload_json  STRING,
  event_ts      DATETIME,
  dt            DATE         NOT NULL,
  loaded_at     DATETIME
) ENGINE=OLAP
DUPLICATE KEY(tenant_id, run_id, seq)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 8
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "DAY",
  "dynamic_partition.start" = "-90",
  "dynamic_partition.end" = "3",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "8",
  "dynamic_partition.replication_num" = "1"
);

-- fact_model_calls：step 级模型调用（v3 event 的 model.call，成本四元组已
-- 由 bus.build_run_event 提升进顶层列，见 eventbus/schemas.py 顶部注释）。
CREATE TABLE IF NOT EXISTS fact_model_calls (
  tenant_id         VARCHAR(36)  NOT NULL,
  run_id            VARCHAR(36)  NOT NULL,
  seq               BIGINT       NOT NULL,
  env               VARCHAR(8),
  agent_name        VARCHAR(64),
  agent_version     VARCHAR(64),
  prompt_version    VARCHAR(64),
  model_name        VARCHAR(128) COMMENT '取自 payload.model，可能为空',
  -- 同 fact_agent_runs.source_event_type：routine load WHERE 只能引用
  -- 目标表真实列，不能引用抽取阶段的原始别名。
  source_event_type VARCHAR(24)  COMMENT '原始 event_type，供 routine load WHERE 过滤',
  tokens_in         BIGINT,
  tokens_out        BIGINT,
  cost_usd          DOUBLE,
  latency_ms        BIGINT,
  -- 取自 payload.error 是否存在（routine load 列映射 COALESCE 判空）；
  -- 当前 runner 尚未对每次 model.call 显式回填该信号（3A5-1 范围内待补），
  -- 摄取不到时落 NULL——3A2-4 的 mv_model_daily_calls_failure_rate 只把
  -- success 非空的行计入失败率分母，NULL 不当「成功」处理，避免把「不知道」
  -- 悄悄算成「没失败」。
  success           BOOLEAN      COMMENT 'true=成功 false=失败 NULL=当前无信号',
  event_ts          DATETIME,
  dt                DATE         NOT NULL,
  loaded_at         DATETIME
) ENGINE=OLAP
DUPLICATE KEY(tenant_id, run_id, seq)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 8
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "DAY",
  "dynamic_partition.start" = "-90",
  "dynamic_partition.end" = "3",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "8",
  "dynamic_partition.replication_num" = "1"
);

-- fact_tool_calls：tool.call/tool.result/tool.blocked 三态。
CREATE TABLE IF NOT EXISTS fact_tool_calls (
  tenant_id     VARCHAR(36)  NOT NULL,
  run_id        VARCHAR(36)  NOT NULL,
  seq           BIGINT       NOT NULL,
  env           VARCHAR(8),
  agent_name    VARCHAR(64),
  tool_name     VARCHAR(128) COMMENT '取自 payload.tool_name，可能为空',
  tool_version  VARCHAR(64),
  event_type    VARCHAR(24)  COMMENT 'tool.call|tool.result|tool.blocked',
  latency_ms    BIGINT,
  event_ts      DATETIME,
  dt            DATE         NOT NULL,
  loaded_at     DATETIME
) ENGINE=OLAP
DUPLICATE KEY(tenant_id, run_id, seq)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 8
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "DAY",
  "dynamic_partition.start" = "-90",
  "dynamic_partition.end" = "3",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "8",
  "dynamic_partition.replication_num" = "1"
);

-- fact_retrievals：retrieval.* 事件（3A5-1 才由 runner 增发，本任务时点无
-- 真实上游流量——建表先行，摄取脚本已按 event_type 前缀 'retrieval.' 预留
-- 匹配规则，3A5-1 落地后无需改表结构）。
CREATE TABLE IF NOT EXISTS fact_retrievals (
  tenant_id     VARCHAR(36)  NOT NULL,
  run_id        VARCHAR(36)  NOT NULL,
  seq           BIGINT       NOT NULL,
  env           VARCHAR(8),
  agent_name    VARCHAR(64),
  source        VARCHAR(64)  COMMENT '取自 payload.source（memory_ids 来源）',
  result_count  INT,
  top_score     DOUBLE,
  -- 同 fact_agent_runs.source_event_type。
  source_event_type VARCHAR(24) COMMENT '原始 event_type，供 routine load WHERE 过滤',
  event_ts      DATETIME,
  dt            DATE         NOT NULL,
  loaded_at     DATETIME
) ENGINE=OLAP
DUPLICATE KEY(tenant_id, run_id, seq)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "DAY",
  "dynamic_partition.start" = "-90",
  "dynamic_partition.end" = "3",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "4",
  "dynamic_partition.replication_num" = "1"
);

-- fact_handoffs：agent.handoff 事件。
CREATE TABLE IF NOT EXISTS fact_handoffs (
  tenant_id     VARCHAR(36)  NOT NULL,
  run_id        VARCHAR(36)  NOT NULL,
  seq           BIGINT       NOT NULL,
  env           VARCHAR(8),
  from_agent    VARCHAR(64),
  to_agent      VARCHAR(64),
  reason        STRING,
  -- 同 fact_agent_runs.source_event_type。
  source_event_type VARCHAR(24) COMMENT '原始 event_type，供 routine load WHERE 过滤',
  event_ts      DATETIME,
  dt            DATE         NOT NULL,
  loaded_at     DATETIME
) ENGINE=OLAP
DUPLICATE KEY(tenant_id, run_id, seq)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "DAY",
  "dynamic_partition.start" = "-90",
  "dynamic_partition.end" = "3",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "4",
  "dynamic_partition.replication_num" = "1"
);

-- fact_outcomes：H2 冻结契约（3A0-5，decision.settled 九字段）← PG
-- decision_outcomes 批同步。Unique(decision_id, window)——列名改
-- settle_window（PG 侧列名是 window，但 WINDOW 是 Doris/MySQL 保留字，
-- 裸写会撞窗口函数语法；改名比每处引用都加反引号更不容易漏改，记入
-- ADR-02「fact_outcomes 列名偏离」）。
CREATE TABLE IF NOT EXISTS fact_outcomes (
  decision_id       VARCHAR(36)  NOT NULL,
  settle_window     VARCHAR(16)  NOT NULL COMMENT '= PG decision_outcomes.window',
  id                VARCHAR(36)  NOT NULL,
  tenant_id         VARCHAR(36)  NOT NULL,
  -- dt 挪到 key 列段（同 fact_agent_runs 处理，MoW 分区列必须是 key 列）。
  dt                DATE         NOT NULL COMMENT '分区键：DATE(settle_at)',
  env               VARCHAR(8),
  -- playbook_id/playbook_version：不是 decision.settled 事件契约本身的字段
  -- （H2 冻结的九字段不含它们），是批同步 SELECT 时 JOIN agent_decisions
  -- 补的分析增强列（3A2-4 的 mv_tenant_playbook_daily_hitrate 要按剧本
  -- 聚合命中率，没有这两列就无法按剧本切片），见 ADR-02「fact_outcomes
  -- 增强列」一节。
  playbook_id       VARCHAR(128),
  playbook_version  VARCHAR(64),
  settle_at         DATETIME,
  settled_at        DATETIME,
  observed_signal   VARCHAR(128),
  observed_delta    DOUBLE,
  baseline_value    DOUBLE,
  baseline_source   VARCHAR(24),
  verdict           VARCHAR(16)  COMMENT 'hit|miss|inconclusive|confounded',
  confounded_reason VARCHAR(64),
  feeds_rsi         BOOLEAN,
  actual_cost_cents INT,
  correlation_version INT COMMENT '4F exact outcome/metric correlation schema',
  metric_name       VARCHAR(64) COMMENT 'Metric Registry identity',
  metric_version    INT COMMENT 'Metric Registry immutable version',
  source_signal_id  VARCHAR(36) COMMENT 'Exact ORDER signal id; empty means unlinked',
  created_at        DATETIME,
  synced_at         DATETIME
) ENGINE=OLAP
UNIQUE KEY(decision_id, settle_window, id, tenant_id, dt)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "MONTH",
  "dynamic_partition.start" = "-24",
  "dynamic_partition.end" = "1",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "4",
  "dynamic_partition.replication_num" = "1"
);

-- ---- 以下五张表：plan.md §7.1 标注落地波次 3B/3D/3E，batch3A-plan.md
-- "明确不做（顺延）"表逐字列明"fact_evaluations/rewards/experiments/
-- training_samples 数据接入 → 3B/3D/3E（空表先建，上游未生）"——3A2-2 只
-- 建表结构，不接摄取（即便 3B 的 PG 侧表此刻可能已存在，接入仍按批次计划
-- 顺延，避免与后续批次的同名任务重复施工，见 ADR-02）。列集合为占位
-- 设计，接入时按 3B/3D/3E 实测的真实上游精化，不视为字段契约冻结。

CREATE TABLE IF NOT EXISTS fact_evaluations (
  eval_run_id  VARCHAR(36)  NOT NULL,
  case_id      VARCHAR(36)  NOT NULL,
  tenant_id    VARCHAR(36)  NOT NULL,
  -- dt 挪到 key 列段（MoW 分区列必须是 key 列，同 fact_agent_runs）。
  dt           DATE         NOT NULL,
  env          VARCHAR(8),
  suite_id     VARCHAR(36),
  score        DOUBLE,
  gate_passed  BOOLEAN,
  event_ts     DATETIME,
  synced_at    DATETIME
) ENGINE=OLAP
UNIQUE KEY(eval_run_id, case_id, tenant_id, dt)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "MONTH",
  "dynamic_partition.start" = "-24",
  "dynamic_partition.end" = "1",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "4",
  "dynamic_partition.replication_num" = "1"
);

CREATE TABLE IF NOT EXISTS fact_rewards (
  reward_id    VARCHAR(36)  NOT NULL,
  tenant_id    VARCHAR(36)  NOT NULL,
  dt           DATE         NOT NULL,
  env          VARCHAR(8),
  decision_id  VARCHAR(36),
  eval_run_id  VARCHAR(36),
  reward_value DOUBLE,
  event_ts     DATETIME,
  synced_at    DATETIME
) ENGINE=OLAP
UNIQUE KEY(reward_id, tenant_id, dt)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "MONTH",
  "dynamic_partition.start" = "-24",
  "dynamic_partition.end" = "1",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "4",
  "dynamic_partition.replication_num" = "1"
);

CREATE TABLE IF NOT EXISTS fact_feedback (
  tenant_id    VARCHAR(36)  NOT NULL,
  id           VARCHAR(36)  NOT NULL,
  env          VARCHAR(8),
  decision_id  VARCHAR(36),
  source       VARCHAR(32)  COMMENT 'human_annotation|auto_rejection|...',
  label        VARCHAR(32),
  event_ts     DATETIME,
  dt           DATE         NOT NULL,
  synced_at    DATETIME
) ENGINE=OLAP
DUPLICATE KEY(tenant_id, id)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "MONTH",
  "dynamic_partition.start" = "-24",
  "dynamic_partition.end" = "1",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "4",
  "dynamic_partition.replication_num" = "1"
);

-- 同 fact_outcomes：window 改名 settle_window（Doris/MySQL 保留字）。
CREATE TABLE IF NOT EXISTS fact_experiments (
  experiment_id VARCHAR(36)  NOT NULL,
  variant       VARCHAR(64)  NOT NULL,
  metric        VARCHAR(64)  NOT NULL,
  settle_window VARCHAR(16)  NOT NULL,
  tenant_id     VARCHAR(36)  NOT NULL,
  dt            DATE         NOT NULL,
  env           VARCHAR(8),
  metric_value  DOUBLE,
  sample_size   BIGINT,
  event_ts      DATETIME,
  synced_at     DATETIME
) ENGINE=OLAP
UNIQUE KEY(experiment_id, variant, metric, settle_window, tenant_id, dt)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "MONTH",
  "dynamic_partition.start" = "-24",
  "dynamic_partition.end" = "1",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "4",
  "dynamic_partition.replication_num" = "1"
);

-- fact_cost：唯一一张 Aggregate Key 事实（plan.md §7.2「仅 fact_cost 一类
-- 纯聚合事实」）。SUM 聚合列必须在 AGGREGATE KEY 声明之外，用
-- `SUM` 聚合类型标注；来源是 fact_model_calls 按 tenant/day/model/agent
-- 派生（3A2-4 的 MV 或本任务 ingest 里的定时 rollup，见
-- backend/analytics/ingest/pg_sync.py 对应 job 注释）。
CREATE TABLE IF NOT EXISTS fact_cost (
  tenant_id   VARCHAR(36)  NOT NULL,
  dt          DATE         NOT NULL,
  model_name  VARCHAR(128) NOT NULL,
  agent_name  VARCHAR(64)  NOT NULL,
  env         VARCHAR(8)   NOT NULL,
  tokens_in   BIGINT       SUM DEFAULT "0",
  tokens_out  BIGINT       SUM DEFAULT "0",
  cost_usd    DOUBLE       SUM DEFAULT "0",
  call_count  BIGINT       SUM DEFAULT "0"
) ENGINE=OLAP
AGGREGATE KEY(tenant_id, dt, model_name, agent_name, env)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "DAY",
  "dynamic_partition.start" = "-90",
  "dynamic_partition.end" = "3",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "4",
  "dynamic_partition.replication_num" = "1"
);

-- fact_failures：FAIL_EVENTS + critic.blocked + RiskIncident 合流。
CREATE TABLE IF NOT EXISTS fact_failures (
  tenant_id     VARCHAR(36)  NOT NULL,
  dt            DATE         NOT NULL,
  id            VARCHAR(36)  NOT NULL,
  env           VARCHAR(8),
  run_id        VARCHAR(36),
  source        VARCHAR(32)  COMMENT 'run_event|critic|risk_incident',
  failure_type  VARCHAR(64),
  detail        STRING,
  event_ts      DATETIME,
  loaded_at     DATETIME
) ENGINE=OLAP
DUPLICATE KEY(tenant_id, dt, id)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "DAY",
  "dynamic_partition.start" = "-90",
  "dynamic_partition.end" = "3",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "4",
  "dynamic_partition.replication_num" = "1"
);

-- fact_training_samples ← Dataset Factory（3E）。空表先建（batch3A-plan §9
-- 「后续批次钩子」明确点名）。
CREATE TABLE IF NOT EXISTS fact_training_samples (
  sample_id   VARCHAR(128) NOT NULL,
  tenant_id   VARCHAR(36)  NOT NULL,
  dt          DATE         NOT NULL,
  env         VARCHAR(8),
  source_kind VARCHAR(32),
  label_source VARCHAR(32),
  event_ts    DATETIME,
  synced_at   DATETIME
) ENGINE=OLAP
UNIQUE KEY(sample_id, tenant_id, dt)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "MONTH",
  "dynamic_partition.start" = "-24",
  "dynamic_partition.end" = "1",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "4",
  "dynamic_partition.replication_num" = "1"
);

-- ============================================================
-- fact_domain_events：本任务在 plan.md §7.1 十四表之外新增的第 15 张事实
-- 表，偏离已记 ADR-02。
--
-- 理由：batch3A-plan.md §4.2「3A2-3 接入管道：routine load（run-events/
-- domain-events→事实表）」逐字要求 domain-events 也要有一张 routine load
-- 目标事实表，但 plan.md §7.1 的十四表清单里没有一张字面对应
-- "domain-events 原始事件落地" 的表（各表要么对应 run-events 派生，要么
-- 对应 PG 批同步）。ERP 领域事件（order.created/inventory.adjusted/...）
-- 本身的业务事实已经由 3A7 的 ods_* 批同步表覆盖（更贴近下游查询形态），
-- 所以这张表定位是**原始事件落地层**（供回放/审计/未来 DWD 派生用），不是
-- 冲突的第二份业务事实——两者并存，不是取舍。
-- ============================================================
CREATE TABLE IF NOT EXISTS fact_domain_events (
  tenant_id       VARCHAR(36)  NOT NULL,
  dt              DATE         NOT NULL,
  event_id        VARCHAR(64)  NOT NULL,
  env             VARCHAR(8),
  aggregate_type  VARCHAR(64),
  aggregate_id    VARCHAR(64),
  event_type      VARCHAR(64),
  trace_id        VARCHAR(64),
  occurred_at     DATETIME,
  payload_json    STRING,
  loaded_at       DATETIME
) ENGINE=OLAP
UNIQUE KEY(tenant_id, dt, event_id)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 8
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "DAY",
  "dynamic_partition.start" = "-90",
  "dynamic_partition.end" = "3",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "8",
  "dynamic_partition.replication_num" = "1"
);

-- ============================================================
-- fact_risk_metrics：3A4-1 新增，第 16 张事实表——治「risk-metrics 24h 即焚、
-- 消费端内存攒批即弃」（plan.md §2.2 断点 4 / batch3A-plan.md §4.4「3A4-1」）。
-- 智能层事实表，命名并入同一 fact_ 命名空间（§6.5 规则 2），不新开前缀。
--
-- 上游：Flink risk_job.py 的 1 分钟窗口聚合，7 个指标（tool_call_rate/
-- error_rate/cost_per_min/distinct_tools/sandbox_exec_rate/approval_denied/
-- token_rate，见 backend/flink/metrics_transform.py EXPECTED_METRICS），
-- 每个 (tenant_id, window) 展开成 7 行落 Kafka risk-metrics topic（JSON，
-- 不是 Avro——原因见 routine_load.py 模块 docstring「risk-metrics 实际
-- 序列化形态」一节 / ADR-02），直接对该 topic 建 routine load，不经桥接。
--
-- Key/分区/分桶照 §7.2 惯例：事件类高频追加、不可变 → Duplicate Key；
-- 按天分区 + 动态分区；hash(tenant_id) 分桶。retention 按「明细事实热 90
-- 天」口径（ADR-02「Retention 落地映射」一节，日分区表统一 start=-90）。
CREATE TABLE IF NOT EXISTS fact_risk_metrics (
  tenant_id     VARCHAR(36)  NOT NULL,
  dt            DATE         NOT NULL COMMENT '分区键：DATE(window_start)',
  metric        VARCHAR(32)  NOT NULL COMMENT 'tool_call_rate|error_rate|cost_per_min|distinct_tools|sandbox_exec_rate|approval_denied|token_rate',
  window_start  DATETIME     COMMENT '1 分钟窗口起点',
  window_end    DATETIME     COMMENT '1 分钟窗口终点',
  value         DOUBLE,
  dims_json     STRING       COMMENT '预留维度扩展位；risk_job.py 当前恒发 {}，未启用',
  loaded_at     DATETIME     COMMENT '本行落 Doris 的时间'
) ENGINE=OLAP
DUPLICATE KEY(tenant_id, dt, metric)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "DAY",
  "dynamic_partition.start" = "-90",
  "dynamic_partition.end" = "3",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "4",
  "dynamic_partition.replication_num" = "1"
);
