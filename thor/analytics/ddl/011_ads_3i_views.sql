-- 3I1-2 · ADS 应用视图。ADS 是 Data API 的只读出口，不允许直接从 ODS 取数。
USE thor_analytics;

CREATE VIEW IF NOT EXISTS ads_daily_operations AS
SELECT tenant_id, env, dt, gmv_cents, gross_margin_cents, refunded_cents,
       order_count, cost_cents, hit_count, evaluable_count
FROM dws_tenant_daily;

CREATE VIEW IF NOT EXISTS ads_conversion_funnel AS
SELECT tenant_id, env, dt, channel, exposure_count, click_count,
       add_to_cart_count, conversion_count, gmv_cents
FROM dws_channel_daily;

CREATE VIEW IF NOT EXISTS ads_inventory_turnover AS
SELECT tenant_id, env, dt, inventory_turnover
FROM dws_tenant_daily;

-- 3I3 endpoint contracts.  These are deliberately separate from the compact
-- ``ads_daily_operations`` view above: the six migrated endpoints return
-- long-lived JSON documents, not a single aggregate value.  Each view emits
-- a structured row shape that DataAPI's response shaper folds back into that
-- document.  Every source is DWS/DWD (or the existing fact/dim warehouse
-- layer); no request-serving endpoint is allowed to read ODS/PG directly.

CREATE VIEW IF NOT EXISTS ads_commerce_overview AS
WITH tenant_rollup AS (
  SELECT tenant_id, env, MAX(dt) AS dt,
         SUM(order_count) AS order_count,
         MAX(dt) AS last_order_at
  FROM dws_tenant_daily
  GROUP BY tenant_id, env
), sku_rollup AS (
  SELECT tenant_id, env, COUNT(DISTINCT product_id) AS active_products
  FROM dws_sku_daily
  GROUP BY tenant_id, env
), inventory_rollup AS (
  SELECT tenant_id, env,
         SUM(CASE WHEN qty_delta > 0 THEN qty_delta ELSE 0 END) AS available,
         CAST(0 AS BIGINT) AS reserved,
         CAST(0 AS BIGINT) AS low_stock
  FROM dwd_inventory_movement
  GROUP BY tenant_id, env
), status_rollup AS (
  SELECT tenant_id, env, order_status AS order_status,
         COUNT(DISTINCT order_id) AS status_count
  FROM dwd_order_item_detail
  GROUP BY tenant_id, env, order_status
)
SELECT t.tenant_id, t.env, t.dt,
       'own_store' AS channel, 'connected' AS channel_state,
       COALESCE(s.active_products, 0) AS active_products,
       COALESCE(i.available, 0) AS inventory_available,
       COALESCE(i.reserved, 0) AS inventory_reserved,
       COALESCE(i.low_stock, 0) AS inventory_low_stock,
       r.order_status, COALESCE(r.status_count, 0) AS order_count,
       CAST(0 AS BIGINT) AS failed_listing,
       CAST(0 AS BIGINT) AS failed_collection,
       t.last_order_at
FROM tenant_rollup t
LEFT JOIN sku_rollup s ON s.tenant_id = t.tenant_id AND s.env = t.env
LEFT JOIN inventory_rollup i ON i.tenant_id = t.tenant_id AND i.env = t.env
LEFT JOIN status_rollup r ON r.tenant_id = t.tenant_id AND r.env = t.env;

CREATE VIEW IF NOT EXISTS ads_crm_overview AS
SELECT tenant_id, env, dt,
       total_contacts, at_risk, open_tasks,
       contact_status, contact_status_count
FROM dwd_crm_overview_daily;

CREATE VIEW IF NOT EXISTS ads_settlement_report AS
SELECT tenant_id, env, dt, currency, period,
       sales_cents, commission_cents, refund_cents,
       commission_refund_cents, payout_cents, payout_reversal_cents,
       net_cents, net_rate, commission_rate
FROM dwd_settlement_report_daily;

CREATE VIEW IF NOT EXISTS ads_agent_metrics AS
SELECT tenant_id, env, dt, agent_type, status,
       runs, avg_duration_ms, fallback_runs
FROM dwd_agent_metrics_daily;

CREATE VIEW IF NOT EXISTS ads_platform_overview AS
SELECT tenant_id, env, dt,
       tenants, users, disabled_users, active_runs, total_runs,
       agent_active_runs, agent_total_runs, total_tokens,
       paused_tenants, shop_json
FROM dwd_platform_overview_daily;

CREATE VIEW IF NOT EXISTS ads_usage_summary AS
SELECT tenant_id, env, dt, kind, quantity
FROM dwd_usage_summary_daily;
