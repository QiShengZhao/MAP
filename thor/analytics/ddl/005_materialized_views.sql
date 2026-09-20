-- 3A2-4 · 首批 3 个物化视图（plan.md §7.2「Materialized View」）。
--
-- Doris 4.0 异步物化视图语法（doc: query-acceleration/materialized-view/
-- async-materialized-view）：BUILD IMMEDIATE 建表时立即刷新一次；
-- REFRESH AUTO ON SCHEDULE 定时增量刷新（AUTO 按分区增量，退化到全量兜底）。
-- 单节点 dev 集群数据量小，10 分钟刷新周期足够覆盖验证窗口。
--
-- 依赖：002_fact_tables.sql 必须先执行（fact_model_calls/fact_outcomes 已
-- 建表）。

USE thor_analytics;

-- ① 租户 × 日成本
CREATE MATERIALIZED VIEW IF NOT EXISTS mv_tenant_daily_cost
BUILD IMMEDIATE
REFRESH AUTO ON SCHEDULE EVERY 10 MINUTE
PARTITION BY (dt)
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES ("replication_num" = "1")
AS
SELECT
  tenant_id,
  dt,
  env,
  SUM(cost_usd)   AS total_cost_usd,
  SUM(tokens_in)  AS total_tokens_in,
  SUM(tokens_out) AS total_tokens_out,
  COUNT(*)        AS call_count
FROM fact_model_calls
GROUP BY tenant_id, dt, env;

-- ② 租户 × 剧本 × 日命中率
CREATE MATERIALIZED VIEW IF NOT EXISTS mv_tenant_playbook_daily_hitrate
BUILD IMMEDIATE
REFRESH AUTO ON SCHEDULE EVERY 10 MINUTE
PARTITION BY (dt)
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES ("replication_num" = "1")
AS
SELECT
  tenant_id,
  playbook_id,
  dt,
  env,
  COUNT(*)                                                       AS settled_count,
  SUM(CASE WHEN verdict = 'hit' THEN 1 ELSE 0 END)                AS hit_count,
  SUM(CASE WHEN verdict = 'miss' THEN 1 ELSE 0 END)               AS miss_count,
  SUM(CASE WHEN verdict IN ('inconclusive', 'confounded') THEN 1 ELSE 0 END)
                                                                   AS excluded_count,
  -- 命中率分母只算 hit+miss（inconclusive/confounded 不构成证据，
  -- DecisionOutcome 模型 docstring 原话：「宁可丢样本，不可喂噪声」）。
  CASE WHEN SUM(CASE WHEN verdict IN ('hit','miss') THEN 1 ELSE 0 END) = 0
       THEN NULL
       ELSE SUM(CASE WHEN verdict = 'hit' THEN 1 ELSE 0 END)
            / SUM(CASE WHEN verdict IN ('hit','miss') THEN 1 ELSE 0 END)
  END AS hit_rate
FROM fact_outcomes
WHERE playbook_id != ''
GROUP BY tenant_id, playbook_id, dt, env;

-- ③ 模型 × 日调用与失败率
CREATE MATERIALIZED VIEW IF NOT EXISTS mv_model_daily_calls_failure_rate
BUILD IMMEDIATE
REFRESH AUTO ON SCHEDULE EVERY 10 MINUTE
PARTITION BY (dt)
DISTRIBUTED BY HASH(model_name) BUCKETS 4
PROPERTIES ("replication_num" = "1")
AS
SELECT
  model_name,
  dt,
  env,
  COUNT(*)                                              AS call_count,
  SUM(CASE WHEN success = FALSE THEN 1 ELSE 0 END)       AS failure_count,
  SUM(CASE WHEN success IS NOT NULL THEN 1 ELSE 0 END)   AS known_outcome_count,
  CASE WHEN SUM(CASE WHEN success IS NOT NULL THEN 1 ELSE 0 END) = 0
       THEN NULL
       ELSE SUM(CASE WHEN success = FALSE THEN 1 ELSE 0 END)
            / SUM(CASE WHEN success IS NOT NULL THEN 1 ELSE 0 END)
  END AS failure_rate
FROM fact_model_calls
WHERE model_name != ''
GROUP BY model_name, dt, env;
