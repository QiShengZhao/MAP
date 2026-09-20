-- 3I1-2 · DWS 日聚合层（只从 DWD/fact 计算，不跳层读 ODS）。
USE thor_analytics;

CREATE TABLE IF NOT EXISTS dws_sku_daily (
  tenant_id           VARCHAR(36) NOT NULL,
  env                 VARCHAR(8) NOT NULL,
  dt                  DATE NOT NULL,
  product_id          VARCHAR(36) NOT NULL,
  exposure_count      BIGINT SUM DEFAULT "0",
  click_count         BIGINT SUM DEFAULT "0",
  add_to_cart_count   BIGINT SUM DEFAULT "0",
  conversion_count    BIGINT SUM DEFAULT "0",
  gmv_cents           BIGINT SUM DEFAULT "0",
  gross_margin_cents  BIGINT SUM DEFAULT "0",
  order_count         BIGINT SUM DEFAULT "0",
  updated_at          DATETIME REPLACE
) ENGINE=OLAP
AGGREGATE KEY(tenant_id, env, dt, product_id)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id, product_id) BUCKETS 8
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "MONTH",
  "dynamic_partition.start" = "-24",
  "dynamic_partition.end" = "1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "8",
  "dynamic_partition.replication_num" = "1"
);

CREATE TABLE IF NOT EXISTS dws_tenant_daily (
  tenant_id           VARCHAR(36) NOT NULL,
  env                 VARCHAR(8) NOT NULL,
  dt                  DATE NOT NULL,
  gmv_cents           BIGINT SUM DEFAULT "0",
  gross_margin_cents  BIGINT SUM DEFAULT "0",
  refunded_cents      BIGINT SUM DEFAULT "0",
  order_count         BIGINT SUM DEFAULT "0",
  inventory_turnover  DOUBLE REPLACE,
  hit_count           BIGINT SUM DEFAULT "0",
  evaluable_count     BIGINT SUM DEFAULT "0",
  cost_cents          BIGINT SUM DEFAULT "0",
  updated_at          DATETIME REPLACE
) ENGINE=OLAP
AGGREGATE KEY(tenant_id, env, dt)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 8
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "MONTH",
  "dynamic_partition.start" = "-24",
  "dynamic_partition.end" = "1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "8",
  "dynamic_partition.replication_num" = "1"
);

CREATE TABLE IF NOT EXISTS dws_channel_daily (
  tenant_id           VARCHAR(36) NOT NULL,
  env                 VARCHAR(8) NOT NULL,
  dt                  DATE NOT NULL,
  channel             VARCHAR(128) NOT NULL,
  exposure_count      BIGINT SUM DEFAULT "0",
  click_count         BIGINT SUM DEFAULT "0",
  add_to_cart_count   BIGINT SUM DEFAULT "0",
  conversion_count    BIGINT SUM DEFAULT "0",
  gmv_cents           BIGINT SUM DEFAULT "0",
  updated_at          DATETIME REPLACE
) ENGINE=OLAP
AGGREGATE KEY(tenant_id, env, dt, channel)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id, channel) BUCKETS 8
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "MONTH",
  "dynamic_partition.start" = "-24",
  "dynamic_partition.end" = "1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "8",
  "dynamic_partition.replication_num" = "1"
);
