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
--
-- ============================================================
-- 3A6-3 · dynamic_partition.create_history_partition 约定（**新建带动态
-- 分区的表照抄这一节**，002/003/004 全部表已按此加好，008 等后续新表也
-- 请遵守——不要再漏掉这个属性）。
--
-- 踩过的坑：不加 create_history_partition，Doris 动态分区只从「当前时间」
-- 往前建 start 个单位的分区，**不会追溯建历史分区**——本机真实栈今天
-- （2026-08-17）建的 ods_orders 曾经只有 p202608/p202609 两个分区（尽管
-- start=-24 写的是「保留 24 个月」），插一行 7 月的历史数据直接报
-- "no partition for this tuple"；更糟的是 pg_sync.py 的 run_all() 把这类
-- executemany 整批失败吞成返回 dict 里的一个 -1，调用方不主动检查就完全
-- 看不到——参见 run_all()/`_pg_sync_tick()` 的失败可见性修复。
--
-- 本机 Doris 4.0.8（apache/doris:fe-4.0.8）真机实测结论：
--   1. ``create_history_partition = "true"`` 时，**CREATE TABLE 语句本身**
--      就会同步建出从 (now - start) 到 (now + end) 的全部历史分区，不需要
--      等后台调度器——实测 MONTH/start=-24/end=1 的表，CREATE TABLE 一
--      执行完 SHOW PARTITIONS 立刻看到 26 个分区（24 个月历史 + 当月 +
--      1 个月未来）。
--   2. ``history_partition_num``（默认 -1 = 不限）会和 start 一起决定实际
--      建出的历史分区数，取**两者中更小的那个**：实测把 history_partition_
--      num 显式设成 6（同一张 start=-24 的表）之后，CREATE TABLE 只建出 6
--      个历史分区（+ 当月 + 1 个月未来 = 8 个），start=-24 被 history_
--      partition_num=6 盖过。本仓目前统一显式写 "-1"（等价于「完全听
--      start 的」），不设更小的 cap——写成显式值只是为了不依赖 Doris 未
--      来版本可能改动的隐式默认值，行为不变。
--   3. 建分区数量上限：``max_dynamic_partition_num``（FE 配置，本机实测
--      读到的当前值是 20000，未被覆盖过的默认值）。本仓两档 retention
--      （MONTH/start=-24 → 26 个分区；DAY/start=-90 → 94 个分区）都远低于
--      这个上限，两档都不会撞上，不需要额外处理。
--   4. **已有表（CREATE TABLE IF NOT EXISTS 是 no-op，不会让线上已建好的
--      表补上历史分区）的补挂路径，本机真机验证过**：
--      ``ALTER TABLE t SET ("dynamic_partition.create_history_partition"
--      = "true", "dynamic_partition.history_partition_num" = "-1")``
--      **能生效，但不是同步的**——ALTER 语句执行完当场 SHOW PARTITIONS
--      分区数不变，历史分区是由 FE 内部的动态分区调度线程按
--      ``dynamic_partition_check_interval_seconds``（FE 配置，默认 600
--      秒/10 分钟）周期性扫描后才补建出来的。本机实测把该 FE 配置临时调
--      低（``ADMIN SET FRONTEND CONFIG ("dynamic_partition_check_interval_
--      seconds" = "5")``）验证过：调低后几秒内历史分区就补齐了，验证完
--      记得把该配置改回 600（它是集群级配置，不是单表属性，别忘记复原）。
--      也就是说：线上补丁 = 对每张已建好的表跑一次上面那条 ALTER，然后要
--      么等最多一个 check interval（默认最长 10 分钟），要么临时调低
--      check interval 加速验证；**不需要、也没有更快的手工 ADD PARTITION
--      路径**——ALTER 本身已经是官方支持的补挂方式，是"异步生效"不是"不
--      生效"。本仓 002/003/004 覆盖的 23 张已建表已经在 2026-08-17 用这条
--      路径真机补挂过一轮（不是空谈，SHOW PARTITIONS 逐张复核过分区数）。
-- ============================================================

USE thor_analytics;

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
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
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
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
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
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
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
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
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
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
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
  "dynamic_partition.create_history_partition" = "true",
  "dynamic_partition.history_partition_num" = "-1",
  "dynamic_partition.prefix" = "p",
  "dynamic_partition.buckets" = "8",
  "dynamic_partition.replication_num" = "1"
);
