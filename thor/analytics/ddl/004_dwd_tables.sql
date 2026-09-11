-- 3A7-2 · DWD 首表：订单明细宽表（验证 ODS→DWD 分层链路，batch3A-plan §9.2）。
--
-- 分层前缀 dwd_。本批次只做这一张验证表，DWS/ADS/指标注册表/取数服务全部
-- 在 3I（batch3A-plan §9.3「本组只做 ODS + 一张 DWD 验证表」）。
--
-- 上游：ods_order_items JOIN ods_orders JOIN ods_products（Doris 内
-- INSERT ... SELECT，见 backend/analytics/ingest/pg_sync.py 里
-- DWD_ORDER_ITEM_DETAIL_JOB 的注释——这一步不再回 PG，是 Doris 内部
-- 表间物化，复用同一个 scheduler 注册器 job 的收尾阶段）。
--
-- create_history_partition/history_partition_num 约定（3A6-3）：见
-- ddl/003_ods_tables.sql 顶部「3A6-3」一节。

USE thor_analytics;

CREATE TABLE IF NOT EXISTS dwd_order_item_detail (
  order_item_id      VARCHAR(36)  NOT NULL,
  tenant_id           VARCHAR(36)  NOT NULL,
  -- dt 挪到 key 列段：Doris MoW Unique Key 表要求分区列必须是 key 列
  -- （见 ddl/002_fact_tables.sql/003_ods_tables.sql 同一处理，记入 ADR-02）。
  dt                  DATE         NOT NULL COMMENT '分区键：随订单 DATE(order_created_at)',
  env                 VARCHAR(8),
  order_id            VARCHAR(36),
  order_no            VARCHAR(32),
  order_status        VARCHAR(32),
  seller_tenant_id    VARCHAR(36),
  user_id             VARCHAR(36),
  product_id          VARCHAR(36),
  product_name        VARCHAR(255),
  category_id         VARCHAR(36),
  variant_sku         VARCHAR(64),
  unit_price_cents    BIGINT,
  qty                 INT,
  shipped_qty         INT,
  refunded_qty        INT,
  returned_qty        INT,
  cancelled_qty       INT,
  discount_cents      BIGINT,
  tax_cents           BIGINT,
  refunded_cents      BIGINT,
  -- 行净额（分）：(unit_price_cents * qty) - discount_cents，派生列，写入
  -- 时算好，避免每次查询都在 Doris 侧重算。
  net_amount_cents    BIGINT,
  order_created_at    DATETIME,
  loaded_at           DATETIME
) ENGINE=OLAP
UNIQUE KEY(order_item_id, tenant_id, dt)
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
