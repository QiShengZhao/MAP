-- 3I1-1 · 业务域 DWD 明细宽表。
--
-- 业务域数仓使用 ods_/dwd_/dws_/ads_ 命名空间；智能层 dim_/fact_ 保持
-- ADR-25 的既有命名。所有表都带 tenant_id + env，避免 sim/prod 混算。
USE thor_analytics;

CREATE TABLE IF NOT EXISTS dwd_funnel_event_detail (
  event_id       VARCHAR(36) NOT NULL,
  tenant_id      VARCHAR(36) NOT NULL,
  dt             DATE NOT NULL,
  env            VARCHAR(8) NOT NULL,
  event          VARCHAR(32),
  session_id     VARCHAR(64),
  product_id     VARCHAR(36),
  order_id       VARCHAR(36),
  channel        VARCHAR(128),
  variant_id     VARCHAR(36),
  event_at       DATETIME,
  loaded_at      DATETIME
) ENGINE=OLAP
UNIQUE KEY(event_id, tenant_id, dt)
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

CREATE TABLE IF NOT EXISTS dwd_inventory_movement (
  movement_id    VARCHAR(36) NOT NULL,
  tenant_id      VARCHAR(36) NOT NULL,
  dt             DATE NOT NULL,
  env            VARCHAR(8) NOT NULL,
  warehouse_id   VARCHAR(36),
  product_id     VARCHAR(36),
  variant_id     VARCHAR(36),
  qty_delta      INT,
  movement_type  VARCHAR(32),
  reference_id   VARCHAR(36),
  occurred_at    DATETIME,
  loaded_at      DATETIME
) ENGINE=OLAP
UNIQUE KEY(movement_id, tenant_id, dt)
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

-- Endpoint-contract detail snapshots.  These are the narrow DWD interfaces
-- owned by the corresponding PG→Doris loaders; ADS views consume them rather
-- than reaching back to ODS or an OLTP connection.
CREATE TABLE IF NOT EXISTS dwd_crm_overview_daily (
  tenant_id             VARCHAR(36) NOT NULL,
  env                   VARCHAR(8) NOT NULL,
  dt                    DATE NOT NULL,
  contact_status        VARCHAR(24) NOT NULL DEFAULT '',
  total_contacts        BIGINT,
  at_risk               BIGINT,
  open_tasks             BIGINT,
  contact_status_count  BIGINT,
  loaded_at             DATETIME
) ENGINE=OLAP
DUPLICATE KEY(tenant_id, env, dt, contact_status)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 8
PROPERTIES ("replication_num" = "1");

CREATE TABLE IF NOT EXISTS dwd_settlement_report_daily (
  tenant_id               VARCHAR(36) NOT NULL,
  env                     VARCHAR(8) NOT NULL,
  dt                      DATE NOT NULL,
  currency                VARCHAR(8) NOT NULL,
  period                  VARCHAR(16) NOT NULL DEFAULT '',
  sales_cents             BIGINT,
  commission_cents        BIGINT,
  refund_cents            BIGINT,
  commission_refund_cents BIGINT,
  payout_cents            BIGINT,
  payout_reversal_cents   BIGINT,
  net_cents               BIGINT,
  net_rate                DOUBLE,
  commission_rate         DOUBLE,
  loaded_at               DATETIME
) ENGINE=OLAP
DUPLICATE KEY(tenant_id, env, dt, currency, period)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 8
PROPERTIES ("replication_num" = "1");

CREATE TABLE IF NOT EXISTS dwd_agent_metrics_daily (
  tenant_id       VARCHAR(36) NOT NULL,
  env             VARCHAR(8) NOT NULL,
  dt              DATE NOT NULL,
  agent_type      VARCHAR(64) NOT NULL DEFAULT '',
  status          VARCHAR(32) NOT NULL DEFAULT '',
  runs            BIGINT,
  avg_duration_ms DOUBLE,
  fallback_runs   BIGINT,
  loaded_at       DATETIME
) ENGINE=OLAP
DUPLICATE KEY(tenant_id, env, dt, agent_type, status)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 8
PROPERTIES ("replication_num" = "1");

CREATE TABLE IF NOT EXISTS dwd_platform_overview_daily (
  tenant_id         VARCHAR(36) NOT NULL,
  env               VARCHAR(8) NOT NULL,
  dt                DATE NOT NULL,
  tenants           BIGINT,
  users             BIGINT,
  disabled_users    BIGINT,
  active_runs       BIGINT,
  total_runs        BIGINT,
  agent_active_runs BIGINT,
  agent_total_runs  BIGINT,
  total_tokens      BIGINT,
  paused_tenants    BIGINT,
  shop_json         STRING,
  loaded_at         DATETIME
) ENGINE=OLAP
DUPLICATE KEY(tenant_id, env, dt)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 8
PROPERTIES ("replication_num" = "1");

CREATE TABLE IF NOT EXISTS dwd_usage_summary_daily (
  tenant_id  VARCHAR(36) NOT NULL,
  env        VARCHAR(8) NOT NULL,
  dt         DATE NOT NULL,
  kind       VARCHAR(32) NOT NULL,
  quantity   BIGINT,
  loaded_at  DATETIME
) ENGINE=OLAP
DUPLICATE KEY(tenant_id, env, dt, kind)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 8
PROPERTIES ("replication_num" = "1");
