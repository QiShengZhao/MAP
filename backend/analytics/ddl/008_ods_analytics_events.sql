-- 3A6-4 · ods_analytics_events（3A 收尾清单第②项：补 analytics_events 的
-- ODS 表，把 services/shop_erp/api.py::analytics_overview 迁到 Doris）。
--
-- 上游：PG analytics_events（ORDER 库，backend/app/domain/models.py:1203
-- AnalyticsEvent；ERP 商家 source=erp + 商城买家 source=shopfront 统一埋点
-- 表）。批同步复用 3A2-3 管道（backend/analytics/ingest/pg_sync.py）。
--
-- env 列口径：analytics_events **没有原生 env/is_test 列**（对照 003 文件
-- 顶部注释的三类既有口径——① orders/order_items 用 is_test 派生 sim/prod；
-- ② products/erp_inventory/customer_profiles 是主数据表，PG 侧本就没有
-- sim/prod 概念，固定写 prod；③ shop_funnel_events 原生带 env 列直接透
-- 传）。analytics_events 的行为形态其实更像③（事件流水，不是主数据），但
-- 它的表结构没有 env 字段、也没有可靠的关联路径能推出 is_test（多数事件
-- 如 page_view 压根不带 order_id，无法反查订单是否仿真单）——因此实际适
-- 用的是②的规则：批同步固定写 env='prod'。这不是遗漏，是"没有信号就不
-- 编造信号"，与 003 文件的既定口径简化保持同一原则，记入 ADR-02。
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

USE map_analytics;

-- ods_analytics_events ← PG analytics_events（ORDER 库）
CREATE TABLE IF NOT EXISTS ods_analytics_events (
  id           VARCHAR(36)  NOT NULL,
  tenant_id    VARCHAR(36)  NOT NULL,
  dt           DATE         NOT NULL COMMENT '分区键：DATE(created_at)',
  env          VARCHAR(8)   COMMENT '无原生 env/is_test 列，固定写 prod（见本文件头注释）',
  source       VARCHAR(16)  COMMENT 'erp=商家端埋点 / shopfront=买家端埋点',
  event        VARCHAR(32),
  actor        VARCHAR(128),
  session_id   VARCHAR(64),
  path         VARCHAR(255),
  meta         STRING       COMMENT 'JSON 序列化为字符串，取字段用 get_json_string()',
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
