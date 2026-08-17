-- 3A7-1 · 业务域 ODS（六域表，按源表镜像）。
--
-- 分层前缀 ods_（batch3A-plan §9.3）。上游：PG 批同步（复用 3A2-3 管道，
-- backend/analytics/ingest/pg_sync.py），只读旁路，对 OLTP 无写、无
-- schema 变更。
--
-- env 列：六域表里只有 shop_funnel_events 在 PG 侧原生带 env 列（二期批次
-- A · N1 归因扩展）；orders/order_items 用 Order.is_test 派生
-- （is_test=true→'sim'，否则'prod'，批同步 job 里转换，见 pg_sync.py
-- ORDERS_SYNC 的列映射注释）；products/erp_inventory/customer_profiles
-- 是主数据/运营表，PG 侧本身没有 sim/prod 概念（不像 agent 决策/run 事件
-- 有真实的仿真流量），批同步固定写 env='prod'——这是已知的口径简化，不是
-- 遗漏，记入 ADR-02「3A7 env 派生口径」一节，3I 如需要更细粒度再改。

USE map_analytics;

-- ods_orders ← PG orders（ORDER 库）
CREATE TABLE IF NOT EXISTS ods_orders (
  id                    VARCHAR(36)  NOT NULL,
  tenant_id             VARCHAR(36)  NOT NULL,
  -- dt 提到 key 列段：Doris MoW Unique Key 表要求分区列必须是 key 列
  -- （建表报错 "Merge-on-Write table's partition column must be KEY
  -- column" 才发现，下面全部 ods_* 表同一处理，记入 ADR-02）。
  dt                    DATE         NOT NULL COMMENT '分区键：DATE(created_at)',
  env                   VARCHAR(8)   COMMENT '派生自 is_test：true→sim，否则 prod',
  seller_tenant_id      VARCHAR(36),
  user_id               VARCHAR(36),
  order_no              VARCHAR(32),
  status                VARCHAR(32),
  is_test               BOOLEAN,
  currency              VARCHAR(8),
  subtotal_cents        BIGINT,
  shipping_fee_cents    BIGINT,
  total_cents           BIGINT,
  discount_cents        BIGINT,
  refunded_cents        BIGINT,
  refunded_tax_cents    BIGINT,
  tax_cents             BIGINT,
  duty_cents            BIGINT,
  fx_rate_to_usd        DOUBLE,
  base_amount_usd_cents BIGINT,
  payment_provider      VARCHAR(16),
  paid_at               DATETIME,
  created_at            DATETIME,
  updated_at            DATETIME,
  synced_at             DATETIME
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
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "8",
  "dynamic_partition.replication_num" = "1"
);

-- ods_order_items ← PG order_items（ORDER 库）
CREATE TABLE IF NOT EXISTS ods_order_items (
  id                 VARCHAR(36)  NOT NULL,
  tenant_id          VARCHAR(36)  NOT NULL,
  dt                 DATE         NOT NULL,
  order_id           VARCHAR(36),
  env                VARCHAR(8)   COMMENT '随所属订单 orders.is_test 派生',
  product_id         VARCHAR(36),
  product_name       VARCHAR(255),
  unit_price_cents   BIGINT,
  qty                INT,
  variant_id         VARCHAR(36),
  variant_sku        VARCHAR(64),
  shipped_qty        INT,
  refunded_qty       INT,
  returned_qty       INT,
  cancelled_qty      INT,
  discount_cents     BIGINT,
  tax_cents          BIGINT,
  created_at         DATETIME     COMMENT '= 所属订单 orders.created_at（order_items 本身无该列）',
  synced_at          DATETIME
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
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "8",
  "dynamic_partition.replication_num" = "1"
);

-- ods_products ← PG products（CATALOG 库）
CREATE TABLE IF NOT EXISTS ods_products (
  id                      VARCHAR(36)  NOT NULL,
  tenant_id               VARCHAR(36)  NOT NULL,
  dt                      DATE         NOT NULL COMMENT '分区键：DATE(created_at)',
  env                     VARCHAR(8)   COMMENT '主数据表，无 sim/prod 概念，固定写 prod',
  name                    VARCHAR(255),
  slug                    VARCHAR(128),
  price_cents             BIGINT,
  currency                VARCHAR(8),
  stock                   INT,
  reserved_stock          INT,
  safety_stock            INT,
  category_id             VARCHAR(36),
  active                  BOOLEAN,
  product_kind            VARCHAR(16),
  created_at              DATETIME,
  updated_at              DATETIME,
  synced_at               DATETIME
) ENGINE=OLAP
UNIQUE KEY(id, tenant_id, dt)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "MONTH",
  "dynamic_partition.start" = "-24",
  "dynamic_partition.end" = "1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "4",
  "dynamic_partition.replication_num" = "1"
);

-- ods_inventory ← PG erp_inventory（CATALOG 库；仓库 × SKU 库存，"inventory
-- 相关" 六域之一——product 主档的 stock/reserved_stock 已随 ods_products
-- 同步，本表补的是分仓明细，两者互补不重复）。
CREATE TABLE IF NOT EXISTS ods_inventory (
  id             VARCHAR(36)  NOT NULL,
  tenant_id      VARCHAR(36)  NOT NULL,
  dt             DATE         NOT NULL COMMENT '分区键：DATE(updated_at)',
  env            VARCHAR(8)   COMMENT '主数据表，无 sim/prod 概念，固定写 prod',
  warehouse_id   VARCHAR(36),
  product_id     VARCHAR(36),
  variant_id     VARCHAR(36),
  qty            INT,
  locked_qty     INT,
  updated_at     DATETIME,
  synced_at      DATETIME
) ENGINE=OLAP
UNIQUE KEY(id, tenant_id, dt)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "MONTH",
  "dynamic_partition.start" = "-24",
  "dynamic_partition.end" = "1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "4",
  "dynamic_partition.replication_num" = "1"
);

-- ods_customers ← PG customer_profiles（CATALOG 库；会员主档，"customers"
-- 域——PG 没有独立 customers 表，会员/客户概念落在 customer_profiles，
-- 与 CrmContact 弱关联，见 app/domain/e2_customers.py 模块 docstring）。
CREATE TABLE IF NOT EXISTS ods_customers (
  id                 VARCHAR(36)  NOT NULL,
  tenant_id          VARCHAR(36)  NOT NULL,
  dt                 DATE         NOT NULL COMMENT '分区键：DATE(created_at)',
  env                VARCHAR(8)   COMMENT '主数据表，无 sim/prod 概念，固定写 prod',
  contact_id         VARCHAR(36),
  user_id            VARCHAR(36),
  tier               VARCHAR(16),
  points_balance     INT,
  store_credit_cents BIGINT,
  subscribed         BOOLEAN,
  created_at         DATETIME,
  updated_at         DATETIME,
  synced_at          DATETIME
) ENGINE=OLAP
UNIQUE KEY(id, tenant_id, dt)
PARTITION BY RANGE(dt) ()
DISTRIBUTED BY HASH(tenant_id) BUCKETS 4
PROPERTIES (
  "replication_num" = "1",
  "dynamic_partition.enable" = "true",
  "dynamic_partition.time_unit" = "MONTH",
  "dynamic_partition.start" = "-24",
  "dynamic_partition.end" = "1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "4",
  "dynamic_partition.replication_num" = "1"
);

-- ods_shop_funnel_events ← PG shop_funnel_events（ORDER 库；六域表里唯一
-- 原生自带 env 列的一张，直接透传，不派生）。
CREATE TABLE IF NOT EXISTS ods_shop_funnel_events (
  id           VARCHAR(36)  NOT NULL,
  tenant_id    VARCHAR(36)  NOT NULL,
  dt           DATE         NOT NULL COMMENT '分区键：DATE(created_at)',
  env          VARCHAR(8)   COMMENT '直接取自 shop_funnel_events.env（原生列）',
  event        VARCHAR(32),
  session_id   VARCHAR(64),
  product_id   VARCHAR(36),
  order_id     VARCHAR(36),
  utm_source   VARCHAR(128),
  utm_medium   VARCHAR(128),
  utm_campaign VARCHAR(128),
  device       VARCHAR(16),
  country      VARCHAR(2),
  placement    VARCHAR(64),
  variant_id   VARCHAR(64),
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
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "8",
  "dynamic_partition.replication_num" = "1"
);
