"""3I6 标准商家报表，所有数字经统一 Data API 适配器读取。"""
from __future__ import annotations

import inspect
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any, Callable, Mapping, Protocol


class DataAPI(Protocol):
    def query(self, metric: str, *, tenant_id: str, dimensions: Mapping[str, Any] | None = None,
              date_from: str | None = None, date_to: str | None = None,
              env: str = "prod") -> Any: ...


@dataclass
class InMemoryDataAPI:
    """本地/测试适配器；生产由 Registry-backed Data API 注入。"""

    values: dict[str, Any]

    def query(self, metric: str, *, tenant_id: str, dimensions: Mapping[str, Any] | None = None,
              date_from: str | None = None, date_to: str | None = None,
              env: str = "prod") -> Any:
        value = self.values.get(metric, 0)
        if callable(value):
            return value(metric=metric, tenant_id=tenant_id, dimensions=dimensions or {},
                         date_from=date_from, date_to=date_to)
        return value


def _number(value: Any) -> float:
    if isinstance(value, Mapping):
        for key in ("value", "total", "amount", "count", "result"):
            if key in value:
                return _number(value[key])
    if isinstance(value, (list, tuple)):
        return sum(_number(x) for x in value)
    try:
        return float(value or 0)
    except (TypeError, ValueError):
        return 0.0


async def _query(api: DataAPI, metric: str, *, tenant_id: str, dimensions: Mapping[str, Any],
                 date_from: str | None = None, date_to: str | None = None) -> Any:
    try:
        # Report adapters may support a date range directly.
        value = api.query(metric, tenant_id=tenant_id, dimensions=dimensions,
                          date_from=date_from, date_to=date_to, env="prod")
    except TypeError as exc:
        # 3I2's synchronous DataAPI uses ``since`` instead of date_from/date_to.
        # Keep the adapter boundary here so report code never calls Doris/PG.
        if "date_from" not in str(exc) and "date_to" not in str(exc):
            raise
        since = datetime.fromisoformat(date_from) if date_from else None
        value = api.query(metric, tenant_id=tenant_id, dimensions=dimensions,
                          since=since, env="prod")
    return await value if inspect.isawaitable(value) else value


async def _query_metric(api: DataAPI, names: tuple[str, ...], *, tenant_id: str,
                        dimensions: Mapping[str, Any], date_from: str | None = None,
                        date_to: str | None = None, optional: bool = False) -> Any:
    """Resolve a Registry name with a migration alias."""
    try:
        from agent.data.analytics.data_api import MetricNotRegistered
    except ImportError:  # pragma: no cover
        MetricNotRegistered = LookupError  # type: ignore[assignment,misc]
    last: Exception | None = None
    for name in names:
        try:
            return await _query(api, name, tenant_id=tenant_id, dimensions=dimensions,
                                date_from=date_from, date_to=date_to)
        except MetricNotRegistered as exc:
            # Data API exposes MetricNotRegistered for aliases not yet in Registry.
            last = exc
    if optional:
        return 0
    if last is not None:
        raise last
    return 0


class ReportService:
    def __init__(self, data_api: DataAPI) -> None:
        self.data_api = data_api

    @staticmethod
    def _window(date_from: str | None, date_to: str | None) -> tuple[str, str]:
        end = date.fromisoformat(date_to) if date_to else date.today()
        start = date.fromisoformat(date_from) if date_from else end
        if start > end:
            raise ValueError("date_from must not be after date_to")
        return start.isoformat(), end.isoformat()

    async def daily(self, tenant_id: str, *, date_from: str | None = None,
                    date_to: str | None = None) -> dict[str, Any]:
        start, end = self._window(date_from, date_to)
        dims = {"grain": "day"}
        values = {
            "gmv": _number(await _query_metric(self.data_api, ("gmv",), tenant_id=tenant_id,
                                                dimensions=dims, date_from=start, date_to=end)),
            "gross_profit": _number(await _query_metric(self.data_api, ("gross_profit", "gross_margin"),
                                                          tenant_id=tenant_id, dimensions=dims,
                                                          date_from=start, date_to=end)),
            "order_count": _number(await _query_metric(self.data_api, ("order_count",), tenant_id=tenant_id,
                                                         dimensions=dims, date_from=start, date_to=end)),
            "refund_rate": _number(await _query_metric(self.data_api, ("refund_rate",), tenant_id=tenant_id,
                                                         dimensions=dims, date_from=start, date_to=end)),
        }
        return {"report": "merchant_daily", "tenant_id": tenant_id, "date_from": start,
                "date_to": end, "currency_unit": "cents", "gmv_cents": values["gmv"],
                "gross_profit_cents": values["gross_profit"], "order_count": int(values["order_count"]),
                "refund_rate": values["refund_rate"]}

    async def funnel(self, tenant_id: str, *, date_from: str | None = None,
                     date_to: str | None = None, channel: str | None = None) -> dict[str, Any]:
        start, end = self._window(date_from, date_to)
        dims = {"grain": "day", "channel": channel} if channel else {"grain": "day"}
        # ``funnel_checkout`` is not yet a separate DWS column in the 3I
        # warehouse contract.  Keep the report executable against the real
        # Registry by falling back to the approved conversion metric until a
        # dedicated checkout source is added; test/in-memory adapters that
        # expose funnel_checkout continue to use it directly.
        names = (("exposure", ("funnel_exposure",)),
                 ("click", ("funnel_click",)),
                 ("add_to_cart", ("funnel_add_to_cart",)),
                 ("checkout", ("funnel_checkout", "funnel_order")),
                 ("order", ("order_count", "funnel_order")))
        stages: list[dict[str, Any]] = []
        previous = None
        for label, metric_names in names:
            count = _number(await _query_metric(self.data_api, metric_names, tenant_id=tenant_id,
                                                dimensions=dims, date_from=start, date_to=end))
            conversion = None if previous in (None, 0) else round(count / previous, 6)
            stages.append({"stage": label, "count": int(count), "conversion_rate": conversion})
            previous = count
        return {"report": "conversion_funnel", "tenant_id": tenant_id, "date_from": start,
                "date_to": end, "channel": channel, "stages": stages}

    async def inventory_turnover(self, tenant_id: str, *, date_from: str | None = None,
                                 date_to: str | None = None) -> dict[str, Any]:
        start, end = self._window(date_from, date_to)
        dims = {"grain": "day"}
        days = _number(await _query_metric(self.data_api, ("inventory_turnover_days", "inventory_turnover"),
                                           tenant_id=tenant_id, dimensions=dims, date_from=start, date_to=end))
        stale = _number(await _query_metric(self.data_api, ("stagnant_inventory",), tenant_id=tenant_id,
                                             dimensions=dims, date_from=start, date_to=end, optional=True))
        stock = _number(await _query_metric(self.data_api, ("inventory_available",), tenant_id=tenant_id,
                                             dimensions=dims, date_from=start, date_to=end, optional=True))
        return {"report": "inventory_turnover", "tenant_id": tenant_id, "date_from": start,
                "date_to": end, "turnover_days": round(days, 2), "stagnant_sku_count": int(stale),
                "available_inventory": int(stock), "stale_warning": stale > 0}


# 生产默认接入 3I2 的统一 Data API；InMemoryDataAPI 只用于本地/测试显式注入。
try:
    from agent.data.analytics.data_api import data_api as default_data_api
except ImportError:  # pragma: no cover - standalone module tooling
    default_data_api = InMemoryDataAPI({})
report_service = ReportService(default_data_api)
