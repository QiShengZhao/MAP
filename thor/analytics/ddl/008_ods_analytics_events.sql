-- 3A6-4 · ods_analytics_events（3A 收尾清单第②项：补 analytics_events 的
-- ODS 表，把 services/shop_erp/api.py::analytics_overview 迁到 Doris）。
--
-- 上游：PG analytics_events（ORDER 库，backend/app/domain/models.py:1203
-- AnalyticsEvent；ERP 商家 source=erp + 商城买家 source=shopfront 统一埋点
-- 表）。批同步复用 3A2-3 管道（backend/analytics/ingest/pg_sync.py）。
--
-- 4F：CommerceSignal v1 envelope 的 env、actor_scope、locale/context、
-- occurred_at、consent 与 source/version 从 ORDER authority 原样透传。
-- ODS 只读复制，不重算库存、价格、利润或履约事实。
--
-- dt 提到 key 列段：与 003/004 两文件同一处理——Doris MoW Unique Key 表
-- 的分区列必须是 key 列。
--
-- meta 列存成 STRING（不是原生 JSON 类型）：本仓 Doris 侧目前没有 JSON 列
-- 类型的先例，dim_agent_version.content_snapshot 对结构化快照就是走
-- STRING（JSON 序列化为文本），这里同一处理；查询时用
-- get_json_string(meta, '$.xxx') 取字段（见 app/analytics/service.py
-- ANALYTICS_EVENTS_TOP_PRODUCTS/TOP_SEARCHES 两个查询定义），本机 Doris
-- 5.7.99 协议兼容层已验证 get_json_string 可用。
--
-- BUCKETS 8：与 ods_order_items/ods_orders/ods_shop_funnel_events 同挡
-- （行为事件流水，高基数/高写入量），不是 ods_products 这类主数据表的 4。
--
-- dynamic_partition.create_history_partition：本文件建表时漏挂过这个属性
-- （动工先于 003 文件补上这段约定注释），已按该注释补上——不加的话 Doris
-- 只从「当前时间」往前建 start 个单位的分区，不会追溯建历史分区，插一行
-- 历史日期数据会直接报 "no partition for this tuple" 且被 pg_sync.py 的
-- run_all() 吞成 -1（该注释块本身、以及"已建表用 ALTER TABLE ... SET (...)
-- 补挂 + 等/调低 dynamic_partition_check_interval_seconds"的补丁路径，见
-- ddl/003_ods_tables.sql 头部「3A6-3 · dynamic_partition.create_history_
-- partition 约定」一节，本表照抄同一套参数，不另发明）。

USE thor_analytics;

-- ods_analytics_events ← PG analytics_events（ORDER 库）
CREATE TABLE IF NOT EXISTS ods_analytics_events (
  id           VARCHAR(36)  NOT NULL,
  tenant_id    VARCHAR(36)  NOT NULL,
  dt           DATE         NOT NULL COMMENT '分区键：DATE(created_at)',
  env          VARCHAR(8),
  source       VARCHAR(16)  COMMENT 'erp=商家端埋点 / shopfront=买家端埋点',
  event        VARCHAR(32),
  actor        VARCHAR(128),
  actor_scope  VARCHAR(24),
  session_id   VARCHAR(64),
  locale       VARCHAR(16),
  context      STRING       COMMENT '经过 allowlist 的上下文 JSON',
  path         VARCHAR(255),
  meta         STRING       COMMENT 'JSON 序列化为字符串，取字段用 get_json_string()',
  occurred_at  DATETIME,
  consent      VARCHAR(24),
  source_version VARCHAR(32),
  schema_version INT,
  event_version INT,
  idempotency_key VARCHAR(128),
  created_at   DATETIME,
  synced_at    DATETIME
) ENGINE=OLAP
UNIQUE KEY(id, tenant_id, dt)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 8
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "MONTH",
  "dynamic_partition.start" = "-24",
  "dynamic_partition.end" = "1",
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "8",
  "dynamic_partition.replication_num" = "1"
);
