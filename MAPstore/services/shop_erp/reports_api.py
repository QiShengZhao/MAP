"""Operational commerce reports owned by shop-erp.

Production routes ``/v1/erp/*`` directly to the split ERP service. These
launch-critical reports aggregate owner-service DTOs over internal RPC instead
of importing platform report tables or opening another service's database.
"""
from __future__ import annotations

from datetime import date, datetime, time, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query

from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.contracts import order as order_contract
from MAPstore.runtime.auth import AuthContext, get_auth
from MAPstore.services.shop_erp.order_client import erp_order_client

router = APIRouter(prefix="/v1/erp/reports", tags=["shop-erp-reports"])


def _window(date_from: str | None, date_to: str | None) -> tuple[date, date]:
    try:
        end = date.fromisoformat(date_to) if date_to else date.today()
        start = date.fromisoformat(date_from) if date_from else end
    except ValueError as exc:
        raise HTTPException(422, "dates must use YYYY-MM-DD") from exc
    if start > end:
        raise HTTPException(422, "date_from must not be after date_to")
    if (end - start).days > 365:
        raise HTTPException(422, "report window must not exceed 366 days")
    return start, end


def _dt(day: date) -> datetime:
    return datetime.combine(day, time.min)


def _created_in_window(order: dict, start: date, end: date) -> bool:
    value = order.get("created_at")
    if not value:
        return False
    try:
        created = datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        return False
    return start <= created <= end


async def build_daily_report(tenant_id: str, start: date, end: date) -> dict:
    # Fetch by seller ownership and filter on authoritative created_at locally.
    # The response declares the RPC bound rather than pretending completeness.
    fetched = await erp_order_client.tenant_orders(tenant_id, limit=500)
    orders = [row for row in fetched
              if not row.get("is_test") and _created_in_window(row, start, end)]
    paid_states = set(order_contract.PAID_STATUSES) | {order_contract.REFUNDED}
    paid = [row for row in orders if row.get("status") in paid_states]
    gmv = sum(int(row.get("total_cents") or 0) for row in paid)
    refunded = sum(int(row.get("refunded_cents") or 0) for row in paid)
    return {
        "report": "merchant_daily", "tenant_id": tenant_id,
        "date_from": start.isoformat(), "date_to": end.isoformat(),
        "currency_unit": "cents", "gmv_cents": gmv,
        "net_collected_cents": max(0, gmv - refunded),
        "refunded_cents": refunded, "order_count": len(paid),
        "refund_rate": round(refunded / gmv, 6) if gmv else 0.0,
        # Cost authority is not in the storefront transaction DTO. Null is
        # distinguishable from a real zero-margin result.
        "gross_profit_cents": None, "gross_profit_available": False,
        "source": "order_rpc", "truncated": len(fetched) >= 500,
    }


async def build_funnel_report(tenant_id: str, start: date, end: date,
                              channel: str | None) -> dict:
    if end != date.today():
        raise HTTPException(
            422, "funnel date_to must be today until event upper-bound RPC is available")
    if channel and channel not in {"shopfront", "storefront", "web"}:
        raise HTTPException(422, "unsupported storefront channel")
    raw = await erp_order_client.analytics_overview(
        tenant_id, source="shopfront", since=_dt(start), limit=5000)
    events = {row.get("event"): int(row.get("cnt") or 0)
              for row in raw.get("events", [])}
    values = (
        ("exposure", int(raw.get("page_views") or 0)),
        ("product_view", events.get("product_view", 0)),
        ("add_to_cart", events.get("add_to_cart", 0)),
        ("checkout", events.get("begin_checkout", 0)),
        ("order", events.get("payment_success", 0)),
    )
    stages = []
    previous = None
    for stage, count in values:
        stages.append({"stage": stage, "count": count,
                       "conversion_rate": (None if previous in (None, 0)
                                           else round(count / previous, 6))})
        previous = count
    return {"report": "conversion_funnel", "tenant_id": tenant_id,
            "date_from": start.isoformat(), "date_to": end.isoformat(),
            "channel": channel or "shopfront", "stages": stages,
            "source": "order_analytics_rpc"}


async def build_inventory_turnover_report(tenant_id: str, start: date,
                                          end: date) -> dict:
    if end != date.today():
        raise HTTPException(
            422, "inventory date_to must be today because inventory is a live snapshot")
    stats = await catalog_client.product_stats(tenant_id=tenant_id)
    trend = await erp_order_client.sales_trend(
        tenant_id, since=_dt(start), until=_dt(end + timedelta(days=1)))
    sold_units = sum(int(row.get("qty") or 0) for row in trend.get("sales", []))
    products = stats.get("products", {})
    available = int(products.get("available") or 0)
    days = (end - start).days + 1
    turnover_days = (round(available / sold_units * days, 2)
                     if sold_units else None)
    return {"report": "inventory_turnover", "tenant_id": tenant_id,
            "date_from": start.isoformat(), "date_to": end.isoformat(),
            "turnover_days": turnover_days, "sold_units": sold_units,
            "available_inventory": available,
            "low_stock_sku_count": int(products.get("low_stock") or 0),
            "stale_warning": bool(available and not sold_units),
            "source": "catalog_and_order_rpc"}


@router.get("/daily")
async def merchant_daily(
        date_from: str | None = Query(None), date_to: str | None = Query(None),
        auth: AuthContext = Depends(get_auth)):
    return await build_daily_report(auth.tenant_id, *_window(date_from, date_to))


@router.get("/funnel")
async def conversion_funnel(
        date_from: str | None = Query(None), date_to: str | None = Query(None),
        channel: str | None = Query(None),
        auth: AuthContext = Depends(get_auth)):
    start, end = _window(date_from, date_to)
    return await build_funnel_report(auth.tenant_id, start, end, channel)


@router.get("/inventory-turnover")
async def inventory_turnover(
        date_from: str | None = Query(None), date_to: str | None = Query(None),
        auth: AuthContext = Depends(get_auth)):
    return await build_inventory_turnover_report(
        auth.tenant_id, *_window(date_from, date_to))
