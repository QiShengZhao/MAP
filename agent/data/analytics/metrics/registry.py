"""Metric Registry service and first-party core metric definitions.

The service is the only consumer-facing way to resolve a metric name.  Data
API, SignalSpec adapters and experiment code can all use ``metric_source`` so
they carry the same Registry identity instead of inventing a second SQL
definition.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from sqlalchemy.ext.asyncio import AsyncSession

from agent.domain.metric_models import MetricSpec, MetricVersion
from agent.governance import metric_repo as repo


@dataclass(frozen=True)
class CoreMetric:
    name: str
    display_name: str
    business_definition: str
    calc_sql: str
    dimensions: tuple[str, ...]
    depends_on_tables: tuple[str, ...]
    owner: str = "analytics"


CORE_METRICS: tuple[CoreMetric, ...] = (
    CoreMetric("gmv", "GMV", "已支付订单商品成交总额（分），不含退款冲回。",
               "SELECT SUM(gmv_cents) AS value FROM dws_tenant_daily WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("dws_tenant_daily",)),
    CoreMetric("gross_margin", "毛利", "成交额减商品成本后的毛利（分）。",
               "SELECT SUM(gross_margin_cents) AS value FROM dws_tenant_daily WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("dws_tenant_daily",)),
    CoreMetric("order_count", "订单数", "窗口内已支付且未取消的订单数量。",
               "SELECT SUM(order_count) AS value FROM dws_tenant_daily WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("dws_tenant_daily",)),
    CoreMetric("funnel_exposure", "漏斗曝光", "窗口内商品曝光事件数量。",
               "SELECT SUM(exposure_count) AS value FROM dws_sku_daily WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day", "sku"), ("dws_sku_daily",)),
    CoreMetric("funnel_click", "漏斗点击", "窗口内商品点击事件数量。",
               "SELECT SUM(click_count) AS value FROM dws_sku_daily WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day", "sku"), ("dws_sku_daily",)),
    CoreMetric("funnel_add_to_cart", "漏斗加购", "窗口内商品加购事件数量。",
               "SELECT SUM(add_to_cart_count) AS value FROM dws_sku_daily WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day", "sku"), ("dws_sku_daily",)),
    CoreMetric("funnel_order", "漏斗成交", "窗口内由漏斗归因的成交事件数量。",
               "SELECT SUM(conversion_count) AS value FROM dws_sku_daily WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day", "sku"), ("dws_sku_daily",)),
    CoreMetric("refund_rate", "退款率", "退款金额占成交金额的比例。",
               "SELECT SUM(refunded_cents) / NULLIF(SUM(gmv_cents), 0) AS value FROM dws_tenant_daily WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("dws_tenant_daily",)),
    CoreMetric("inventory_turnover", "库存周转", "窗口内销售成本与平均库存成本的比值。",
               "SELECT AVG(inventory_turnover) AS value FROM dws_tenant_daily WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("dws_tenant_daily",)),
    CoreMetric("agent_hit_rate", "Agent 命中率", "已结算且可归因决策中的 hit 占比。",
               "SELECT SUM(hit_count) / NULLIF(SUM(evaluable_count), 0) AS value FROM dws_tenant_daily WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("dws_tenant_daily",)),
    CoreMetric("cost", "成本", "窗口内模型与工具调用成本（美分）。",
               "SELECT SUM(cost_cents) AS value FROM dws_tenant_daily WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("dws_tenant_daily",)),
    # Domain-pack signals that do not yet have a dedicated DWS table still
    # resolve through the same Authority.  Their ODS-backed expressions are
    # transitional and are explicitly visible in the dependency metadata.
    CoreMetric("cancel_count", "取消订单数", "窗口内取消订单/取消事件数量。",
               "SELECT COUNT(*) AS value FROM ods_shop_funnel_events WHERE tenant_id = :tenant_id AND env = :env AND event = 'cancel' AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("ods_shop_funnel_events",)),
    CoreMetric("price_change_count", "价格变更数", "窗口内价格变更事件数量。",
               "SELECT COUNT(*) AS value FROM ods_shop_funnel_events WHERE tenant_id = :tenant_id AND env = :env AND event = 'price_change' AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("ods_shop_funnel_events",)),
    CoreMetric("organic_sessions", "自然流量会话数", "窗口内自然搜索带来的会话数。",
               "SELECT COUNT(*) AS value FROM ods_analytics_events WHERE tenant_id = :tenant_id AND env = :env AND event = 'organic_session' AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("ods_analytics_events",)),
    CoreMetric("rank_position", "搜索排名", "窗口内搜索结果的平均排名。",
               "SELECT AVG(rank_position) AS value FROM ods_analytics_events WHERE tenant_id = :tenant_id AND env = :env AND event = 'rank_snapshot' AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("ods_analytics_events",)),
    # 3I3 endpoint adapter identities.  Endpoints consume these names; their
    # calculation remains in ADS/DWS and never falls back to ad-hoc PG SQL on
    # the default path.
    CoreMetric("commerce_overview", "经营总览", "经营总览日聚合。",
               "SELECT channel, channel_state, active_products, inventory_available, inventory_reserved, inventory_low_stock, order_status, order_count, failed_listing, failed_collection, last_order_at FROM ads_commerce_overview WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("ads_commerce_overview",)),
    CoreMetric("crm_overview", "CRM 总览", "CRM 经营日聚合。",
               "SELECT total_contacts, at_risk, open_tasks, contact_status, contact_status_count FROM ads_crm_overview WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("ads_crm_overview",)),
    CoreMetric("settlement_report", "结算报表", "结算日聚合。",
               "SELECT currency, period, sales_cents, commission_cents, refund_cents, commission_refund_cents, payout_cents, payout_reversal_cents, net_cents, net_rate, commission_rate FROM ads_settlement_report WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("ads_settlement_report",)),
    CoreMetric("agent_metrics", "Agent 指标", "Agent 成本与命中率日聚合。",
               "SELECT agent_type, status, runs, avg_duration_ms, fallback_runs FROM ads_agent_metrics WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("ads_agent_metrics",)),
    CoreMetric("platform_overview", "平台总览", "平台日聚合。",
               "SELECT tenants, users, disabled_users, active_runs, total_runs, agent_active_runs, agent_total_runs, total_tokens, paused_tenants, shop_json FROM ads_platform_overview WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("ads_platform_overview",)),
    CoreMetric("usage_summary", "用量总览", "模型/工具成本日聚合。",
               "SELECT kind, quantity FROM ads_usage_summary WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt",
               ("tenant_id", "env", "day"), ("ads_usage_summary",)),
    CoreMetric("sales_trend", "销售趋势", "按日销量与成交额。",
               "SELECT dt, SUM(order_count) AS total_qty, SUM(gmv_cents) AS total_gmv_cents FROM dws_tenant_daily WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt GROUP BY dt ORDER BY dt",
               ("tenant_id", "env", "day"), ("dws_tenant_daily",)),
    CoreMetric("sales_by_product", "商品销售", "按商品销量与成交额。",
               "SELECT product_id, SUM(order_count) AS total_qty, SUM(gmv_cents) AS total_gmv_cents FROM dws_sku_daily WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt GROUP BY product_id",
               ("tenant_id", "env", "day", "product"), ("dws_sku_daily",)),
    # 3C3 L-D: the only fact source used by repeated-tool detection.  The
    # event_type predicate is fixed registry metadata (not caller SQL), and
    # prevents tool.result/tool.blocked rows from being mistaken for another
    # invocation at the same (run_id, seq) key.
    CoreMetric("rsi_fact_tool_calls", "RSI 工具调用事实",
               "按租户/环境读取 tool.call 事实序列。",
               "SELECT run_id, seq, tool_name, event_ts, dt FROM fact_tool_calls WHERE tenant_id = :tenant_id AND env = :env AND dt BETWEEN :start_dt AND :end_dt AND event_type = 'tool.call'",
               ("tenant_id", "env", "run", "day"), ("fact_tool_calls",)),
)

METRIC_ALIASES = {"orders": "order_count", "conversion_rate": "funnel_order"}


def canonical_metric_name(name: str) -> str:
    return METRIC_ALIASES.get(name.strip(), name.strip())


def metric_source(name: str) -> str:
    """Stable SignalSpec source marker shared by agent and report consumers."""
    return f"metric_registry:{canonical_metric_name(name)}"


class MetricRegistry:
    """Application service over the append-only metric repository."""

    async def register(self, session: AsyncSession, **kwargs) -> MetricSpec:
        kwargs["name"] = canonical_metric_name(kwargs["name"])
        return await repo.register_metric(session, **kwargs)

    async def get(self, session: AsyncSession, name: str, *, active_only: bool = False) -> MetricSpec | None:
        return await repo.get_metric(session, canonical_metric_name(name), active_only=active_only)

    async def require(self, session: AsyncSession, name: str, *, active_only: bool = True) -> MetricSpec:
        row = await self.get(session, name, active_only=active_only)
        if row is None:
            raise repo.MetricNotFoundError(f"metric not registered or inactive: {name!r}")
        return row

    async def list(self, session: AsyncSession, *, active_only: bool = False) -> list[MetricSpec]:
        return await repo.list_metrics(session, active_only=active_only)

    async def update(self, session: AsyncSession, *, name: str, **kwargs) -> MetricSpec:
        return await repo.update_metric(session, name=canonical_metric_name(name), **kwargs)

    async def version(self, session: AsyncSession, *, name: str, version: int) -> MetricVersion | None:
        return await repo.get_metric_version(session, name=canonical_metric_name(name), version=version)

    async def seed_core(self, session: AsyncSession) -> list[MetricSpec]:
        """Idempotently register the first 3I0 core set."""
        rows: list[MetricSpec] = []
        for metric in CORE_METRICS:
            current = await self.get(session, metric.name)
            if current is None:
                current = await self.register(
                    session, name=metric.name, display_name=metric.display_name,
                    business_definition=metric.business_definition,
                    calc_sql=metric.calc_sql, dimensions=metric.dimensions,
                    depends_on_tables=metric.depends_on_tables,
                    owner=metric.owner, status="active", created_by="system")
            rows.append(current)
        return rows


registry = MetricRegistry()
