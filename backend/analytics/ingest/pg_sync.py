"""3A2-3 ②：PG→Doris 批同步（decisions/outcomes/版本表→dim/fact；3A7-1 六域
表→ods_*），分钟级。走 scheduler 注册器模式（parallel-plan §3 热点协议 #4，
同 app.scheduling.guard_metrics_job 的写法），本模块 import 时 ``register()``
一次即挂进后台循环，``app.scheduling.job_modules`` 只需追加一行 import。

设计：
- 每个同步目标是一个 ``SyncJob``（PG SELECT → Doris 表，按目标表 UNIQUE KEY
  做批量 INSERT——Doris Unique Key 模型对已存在的 key 值走 INSERT 即是
  upsert 语义，不需要额外的 ON DUPLICATE KEY 语法，这点与 MySQL 不同）。
- ``DORIS_INTERNAL_JOBS`` 是纯 Doris 内 INSERT...SELECT（不读 PG）：
  dwd_order_item_detail 的 ODS→DWD 关联、fact_cost 从 fact_model_calls 的
  SUM 派生——这两步都在 ODS/fact 表已经批同步完之后才有意义，所以
  ``run_all()`` 里排在 PG 同步 job 之后执行。
- env 派生口径（orders/order_items 用 is_test 派生；products/inventory/
  customers 无 sim/prod 概念固定 prod；shop_funnel_events 原生带 env 直接
  透传）见 ddl/003_ods_tables.sql 顶部注释，SQL 与该注释一一对应，改一处
  要同步改另一处。
"""
from __future__ import annotations

import asyncio
import logging
import os
from dataclasses import dataclass

from analytics import doris_client

log = logging.getLogger("analytics.pg_sync")

PG_HOST = os.environ.get("PG_HOST", "127.0.0.1")
PG_PORT = int(os.environ.get("PG_PORT", "5433"))
PG_USER = os.environ.get("PG_USER", "agent_admin")
PG_PASSWORD = os.environ.get("PG_PASSWORD", "agent_admin")
PG_DATABASE = os.environ.get("PG_DATABASE", "agent_platform")

# 生产/容器内网默认值不同（服务名 postgres:5432，见 docker-compose.yml）；
# 本机验证走宿主发布端口（见 ADR-02 部署实况的端口remap）。容器化部署本
# job 时应通过上面几个环境变量整体覆盖。
PG_HOST_INTERNAL = os.environ.get("PG_HOST_INTERNAL", "postgres")

SYNC_INTERVAL_SEC = int(os.environ.get("ANALYTICS_PG_SYNC_INTERVAL_SEC", "60"))


def pg_connect():
    import psycopg2
    import psycopg2.extras

    return psycopg2.connect(
        host=PG_HOST, port=PG_PORT, user=PG_USER, password=PG_PASSWORD,
        dbname=PG_DATABASE, cursor_factory=psycopg2.extras.RealDictCursor,
        connect_timeout=10)


@dataclass(frozen=True)
class SyncJob:
    name: str
    pg_sql: str
    doris_table: str
    columns: tuple[str, ...]


# ---------------------------------------------------------------- dim_* 六表
# dim_model/dim_model_version/dim_prompt_version/dim_tool/dim_application/
# dim_experiment 不在此列——3A 阶段无可用 PG 上游，见
# ddl/001_dim_tables.sql 顶部「上游就绪度」说明，空表先建。
_DIM_JOBS = [
    SyncJob(
        name="dim_tenant",
        pg_sql="SELECT id, name, slug, plan, created_at, now() AS synced_at "
               "FROM tenants",
        doris_table="dim_tenant",
        columns=("id", "name", "slug", "plan", "created_at", "synced_at"),
    ),
    SyncJob(
        name="dim_user",
        pg_sql="SELECT id, is_platform_admin, "
               "(disabled_at IS NOT NULL) AS disabled, created_at, "
               "now() AS synced_at FROM users",
        doris_table="dim_user",
        columns=("id", "is_platform_admin", "disabled", "created_at",
                 "synced_at"),
    ),
    SyncJob(
        name="dim_agent",
        pg_sql="SELECT id, tenant_id, name, model, as_tool, is_default, "
               "enabled, now() AS synced_at FROM agent_defs",
        doris_table="dim_agent",
        columns=("id", "tenant_id", "name", "model", "as_tool", "is_default",
                 "enabled", "synced_at"),
    ),
    SyncJob(
        name="dim_agent_version",
        pg_sql="SELECT id, tenant_id, entity_id, version, "
               "content_snapshot::text AS content_snapshot, created_by, "
               "change_reason, created_at, now() AS synced_at "
               "FROM agent_versions",
        doris_table="dim_agent_version",
        columns=("id", "tenant_id", "entity_id", "version",
                 "content_snapshot", "created_by", "change_reason",
                 "created_at", "synced_at"),
    ),
    SyncJob(
        name="dim_workflow_version",
        pg_sql="SELECT id, tenant_id, entity_id, version, "
               "content_snapshot::text AS content_snapshot, created_by, "
               "change_reason, created_at, now() AS synced_at "
               "FROM workflow_versions",
        doris_table="dim_workflow_version",
        columns=("id", "tenant_id", "entity_id", "version",
                 "content_snapshot", "created_by", "change_reason",
                 "created_at", "synced_at"),
    ),
    SyncJob(
        # plan.md §7.1 原文「dim_skill - Skill 版本表(P4)」，upstream 按字面
        # 理解为 skill_versions（见 ddl/001_dim_tables.sql 同名注释）。
        name="dim_skill",
        pg_sql="SELECT id, tenant_id, entity_id, version, "
               "content_snapshot::text AS content_snapshot, created_by, "
               "change_reason, created_at, now() AS synced_at "
               "FROM skill_versions",
        doris_table="dim_skill",
        columns=("id", "tenant_id", "entity_id", "version",
                 "content_snapshot", "created_by", "change_reason",
                 "created_at", "synced_at"),
    ),
]

# ------------------------------------------------------------- fact_outcomes
# playbook_id/playbook_version 是分析增强列（JOIN agent_decisions 补），不
# 属于 decision.settled 事件契约本身，见 ddl/002_fact_tables.sql 同名注释。
# "window" 是 Doris/MySQL 保留字，PG 侧列名不受影响但查询里加引号更安全。
_FACT_OUTCOMES_JOB = SyncJob(
    name="fact_outcomes",
    pg_sql="""
        SELECT
          d.decision_id, d."window" AS settle_window, d.id, d.tenant_id,
          d.env, ad.playbook_id, ad.playbook_version::text AS playbook_version,
          d.settle_at, d.settled_at, d.observed_signal, d.observed_delta,
          d.baseline_value, d.baseline_source, d.verdict,
          d.confounded_reason, d.feeds_rsi, d.actual_cost_cents,
          d.created_at, d.settle_at::date AS dt, now() AS synced_at
        FROM decision_outcomes d
        LEFT JOIN agent_decisions ad ON ad.id = d.decision_id
    """,
    doris_table="fact_outcomes",
    columns=("decision_id", "settle_window", "id", "tenant_id", "env",
             "playbook_id", "playbook_version", "settle_at", "settled_at",
             "observed_signal", "observed_delta", "baseline_value",
             "baseline_source", "verdict", "confounded_reason", "feeds_rsi",
             "actual_cost_cents", "created_at", "dt", "synced_at"),
)

# ---------------------------------------------------------- 3A7-1 ods_* 六表
_ODS_JOBS = [
    SyncJob(
        name="ods_orders",
        pg_sql="""
            SELECT id, tenant_id,
                   CASE WHEN is_test THEN 'sim' ELSE 'prod' END AS env,
                   seller_tenant_id, user_id, order_no, status, is_test,
                   currency, subtotal_cents, shipping_fee_cents, total_cents,
                   discount_cents, refunded_cents, refunded_tax_cents,
                   tax_cents, duty_cents, fx_rate_to_usd,
                   base_amount_usd_cents, payment_provider, paid_at,
                   created_at, updated_at, created_at::date AS dt,
                   now() AS synced_at
            FROM orders
        """,
        doris_table="ods_orders",
        columns=("id", "tenant_id", "env", "seller_tenant_id", "user_id",
                 "order_no", "status", "is_test", "currency",
                 "subtotal_cents", "shipping_fee_cents", "total_cents",
                 "discount_cents", "refunded_cents", "refunded_tax_cents",
                 "tax_cents", "duty_cents", "fx_rate_to_usd",
                 "base_amount_usd_cents", "payment_provider", "paid_at",
                 "created_at", "updated_at", "dt", "synced_at"),
    ),
    SyncJob(
        name="ods_order_items",
        pg_sql="""
            SELECT oi.id, oi.tenant_id,
                   CASE WHEN o.is_test THEN 'sim' ELSE 'prod' END AS env,
                   oi.order_id, oi.product_id, oi.product_name,
                   oi.unit_price_cents, oi.qty, oi.variant_id,
                   oi.variant_sku, oi.shipped_qty, oi.refunded_qty,
                   oi.returned_qty, oi.cancelled_qty, oi.discount_cents,
                   oi.tax_cents, o.created_at, o.created_at::date AS dt,
                   now() AS synced_at
            FROM order_items oi JOIN orders o ON o.id = oi.order_id
        """,
        doris_table="ods_order_items",
        columns=("id", "tenant_id", "env", "order_id", "product_id",
                 "product_name", "unit_price_cents", "qty", "variant_id",
                 "variant_sku", "shipped_qty", "refunded_qty",
                 "returned_qty", "cancelled_qty", "discount_cents",
                 "tax_cents", "created_at", "dt", "synced_at"),
    ),
    SyncJob(
        name="ods_products",
        pg_sql="""
            SELECT id, tenant_id, 'prod' AS env, name, slug, price_cents,
                   currency, stock, reserved_stock, safety_stock,
                   category_id, active, product_kind, created_at,
                   updated_at, created_at::date AS dt, now() AS synced_at
            FROM products
        """,
        doris_table="ods_products",
        columns=("id", "tenant_id", "env", "name", "slug", "price_cents",
                 "currency", "stock", "reserved_stock", "safety_stock",
                 "category_id", "active", "product_kind", "created_at",
                 "updated_at", "dt", "synced_at"),
    ),
    SyncJob(
        name="ods_inventory",
        pg_sql="""
            SELECT id, tenant_id, 'prod' AS env, warehouse_id, product_id,
                   variant_id, qty, locked_qty, updated_at,
                   updated_at::date AS dt, now() AS synced_at
            FROM erp_inventory
        """,
        doris_table="ods_inventory",
        columns=("id", "tenant_id", "env", "warehouse_id", "product_id",
                 "variant_id", "qty", "locked_qty", "updated_at", "dt",
                 "synced_at"),
    ),
    SyncJob(
        name="ods_customers",
        pg_sql="""
            SELECT id, tenant_id, 'prod' AS env, contact_id, user_id, tier,
                   points_balance, store_credit_cents, subscribed,
                   created_at, updated_at, created_at::date AS dt,
                   now() AS synced_at
            FROM customer_profiles
        """,
        doris_table="ods_customers",
        columns=("id", "tenant_id", "env", "contact_id", "user_id", "tier",
                 "points_balance", "store_credit_cents", "subscribed",
                 "created_at", "updated_at", "dt", "synced_at"),
    ),
    SyncJob(
        name="ods_shop_funnel_events",
        pg_sql="""
            SELECT id, tenant_id, env, event, session_id, product_id,
                   order_id, utm_source, utm_medium, utm_campaign, device,
                   country, placement, variant_id, created_at,
                   created_at::date AS dt, now() AS synced_at
            FROM shop_funnel_events
        """,
        doris_table="ods_shop_funnel_events",
        columns=("id", "tenant_id", "env", "event", "session_id",
                 "product_id", "order_id", "utm_source", "utm_medium",
                 "utm_campaign", "device", "country", "placement",
                 "variant_id", "created_at", "dt", "synced_at"),
    ),
]

ALL_PG_JOBS: tuple[SyncJob, ...] = tuple(
    _DIM_JOBS + [_FACT_OUTCOMES_JOB] + _ODS_JOBS)

# --------------------------------------------------- Doris 内部 INSERT...SELECT
# 不读 PG；必须在上面的 ods_* job 跑完之后执行（读它们刚写入的数据）。
# 值是「语句序列」不是单条 SQL——pymysql 一次 execute() 只能跑一条语句。
#
# fact_cost 是唯一需要 TRUNCATE 前置的一个：它是 Aggregate Key(SUM) 模型
# （见 ddl/002_fact_tables.sql），INSERT...SELECT 的 GROUP BY 结果如果不
# 先清空重灌，每跑一轮 pg_sync_loop tick（默认 60s 一轮）就会把同一批
# tenant×dt×model×agent 的 SUM 再叠加一次——「同一份明细每分钟重新聚合却
# 数字越滚越大」正是本仓最忌讳的"静默做错事"，这里用 TRUNCATE+重建而不是
# 增量更新，用最简单的方式保证幂等（fact_cost 本身是小体量聚合表，全量
# 重建成本可接受；数据量增长后再优化成增量窗口聚合）。
# dwd_order_item_detail 是 Unique Key 模型，INSERT 本身就是 upsert，
# 不需要 TRUNCATE——重复跑只是把同一批行原样覆写一遍，天然幂等。
DORIS_INTERNAL_JOBS: dict[str, tuple[str, ...]] = {
    "dwd_order_item_detail": (
        """
        -- 显式列名列表：INSERT INTO ... SELECT 不带列名列表时是按物理位置
        -- 对齐目标表的建表列序，而不是按名字——dwd_order_item_detail 的
        -- dt 列因 MoW 分区列必须是 key 列的要求被挪到了第 3 位（紧跟
        -- tenant_id，见 ddl/004_dwd_tables.sql），如果 SELECT 输出顺序还
        -- 是"业务直觉顺序"（dt 放最后），就会把 env 的值错位插进 dt 列
        -- ——实测复现："null value for not null column, type=DateV2"
        -- （VARCHAR 值转 DATE 失败退化成 NULL，撞上 NOT NULL 约束）。
        -- 显式列名列表让对齐规则从"位置"变回"名字"，不必手动记生成列序。
        INSERT INTO dwd_order_item_detail (
          order_item_id, tenant_id, dt, env, order_id, order_no,
          order_status, seller_tenant_id, user_id, product_id, product_name,
          category_id, variant_sku, unit_price_cents, qty, shipped_qty,
          refunded_qty, returned_qty, cancelled_qty, discount_cents,
          tax_cents, net_amount_cents, order_created_at, loaded_at
        )
        SELECT
          oi.id AS order_item_id, oi.tenant_id, oi.dt, oi.env, oi.order_id,
          o.order_no, o.status AS order_status, o.seller_tenant_id,
          o.user_id, oi.product_id, oi.product_name, p.category_id,
          oi.variant_sku, oi.unit_price_cents, oi.qty, oi.shipped_qty,
          oi.refunded_qty, oi.returned_qty, oi.cancelled_qty,
          oi.discount_cents, oi.tax_cents,
          (oi.unit_price_cents * oi.qty - oi.discount_cents) AS net_amount_cents,
          oi.created_at AS order_created_at, now() AS loaded_at
        FROM ods_order_items oi
        JOIN ods_orders o ON o.id = oi.order_id AND o.tenant_id = oi.tenant_id
        LEFT JOIN ods_products p
          ON p.id = oi.product_id AND p.tenant_id = oi.tenant_id
        """,
    ),
    "fact_cost_rollup": (
        "TRUNCATE TABLE fact_cost",
        """
        INSERT INTO fact_cost
        SELECT tenant_id, dt, COALESCE(model_name, ''),
               COALESCE(agent_name, ''), COALESCE(env, ''),
               SUM(tokens_in), SUM(tokens_out), SUM(cost_usd), COUNT(*)
        FROM fact_model_calls
        GROUP BY tenant_id, dt, COALESCE(model_name, ''),
                 COALESCE(agent_name, ''), COALESCE(env, '')
        """,
    ),
}


def run_pg_job(pg_conn, doris_conn, job: SyncJob) -> int:
    with pg_conn.cursor() as cur:
        cur.execute(job.pg_sql)
        rows = cur.fetchall()
    if not rows:
        return 0
    placeholders = "(" + ", ".join(["%s"] * len(job.columns)) + ")"
    sql = (f"INSERT INTO {job.doris_table} ({', '.join(job.columns)}) "
           f"VALUES {placeholders}")
    values = [tuple(r[c] for c in job.columns) for r in rows]
    with doris_conn.cursor() as cur:
        cur.executemany(sql, values)
    doris_conn.commit()
    return len(rows)


def run_doris_internal_job(doris_conn, name: str,
                           statements: tuple[str, ...]) -> int:
    affected = 0
    with doris_conn.cursor() as cur:
        for stmt in statements:
            affected = cur.execute(stmt)
    doris_conn.commit()
    return affected or 0


def run_all(*, verbose: bool = True) -> dict[str, int]:
    """跑一整轮全部同步 job；返回 {job_name: 行数}（失败的 job 值为 -1，
    不中断其余 job——单个上游表结构漂移/连接抖动不该拖垮整批同步，同
    guard_metrics_job 对单 target 失败的容错哲学）。"""
    results: dict[str, int] = {}
    pg_conn = pg_connect()
    doris_conn = doris_client.connect()
    try:
        for job in ALL_PG_JOBS:
            try:
                n = run_pg_job(pg_conn, doris_conn, job)
                results[job.name] = n
                if verbose:
                    print(f"[pg_sync] {job.name}: {n} row(s)")
            except Exception:  # noqa: BLE001
                results[job.name] = -1
                log.exception("pg_sync job failed: %s", job.name)
                if verbose:
                    print(f"[pg_sync] {job.name}: FAILED (see log)")
        for name, sql in DORIS_INTERNAL_JOBS.items():
            try:
                n = run_doris_internal_job(doris_conn, name, sql)
                results[name] = n
                if verbose:
                    print(f"[pg_sync] {name} (doris-internal): {n} row(s)")
            except Exception:  # noqa: BLE001
                results[name] = -1
                log.exception("doris-internal job failed: %s", name)
                if verbose:
                    print(f"[pg_sync] {name}: FAILED (see log)")
    finally:
        pg_conn.close()
        doris_conn.close()
    return results


# ------------------------------------------------------------- scheduler 接线
async def pg_sync_loop() -> None:
    """常驻循环：每 ``SYNC_INTERVAL_SEC``（默认 60s，"分钟级"）跑一轮
    ``run_all()``。外层 try/except 兜底，与
    ``app.scheduling.guard_metrics_job.guard_metrics_loop`` 同写法——单轮
    失败不该杀死整个后台任务，下一轮继续。"""
    loop = asyncio.get_event_loop()
    while True:
        try:
            await loop.run_in_executor(None, lambda: run_all(verbose=False))
        except Exception:  # noqa: BLE001
            log.exception("pg_sync loop tick failed")
        await asyncio.sleep(SYNC_INTERVAL_SEC)


def register() -> None:
    """挂进调度注册器。由 ``app.scheduling.job_modules`` import 时调用一次
    ——与 ``guard_metrics_job.register()`` 同约定，不要在别处重复调用。"""
    from app.scheduling import registry

    registry.register(registry.Job(
        name="analytics_pg_sync", fn=pg_sync_loop, kind="background"))


register()
