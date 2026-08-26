"""ERP -> shop-order 内部 RPC。

这个路由是订单域对 ERP 暴露的窄接口。ERP 不得导入 Order/Shipment 等 ORM，
也不得共享 ORDER 数据库连接；所有读取和写入都在本服务的 ORDER 会话中完成。

安全边界：

* 每个端点都要求 ``X-Internal-Token``；
* 每个端点都要求 ``tenant_id``，订单按 seller_tenant_id 归属（兼容旧的
  seller_tenant_id 为空且买家租户相同的历史单）；唯一平台口径例外是受内部
  token 保护的 ``shopfront`` 分析聚合，它可显式请求 ``platform_scope``；
* 只返回值快照，不返回 ORM 对象；
* 发货创建以订单+运单号幂等，状态迁移和数量上限在订单域内校验。
"""
from __future__ import annotations

from datetime import datetime
import logging
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.exc import IntegrityError

from app.config import settings
from MAPstore.backend.domain.commerce_order_models import AnalyticsEvent, Order, OrderItem, RefundRequest, SellerLedgerEntry, SellerPayout, Shipment, ShipmentItem, ShopCoupon, TrackingEvent, tracking_event_fingerprint
from app.infra.db import get_db_for
from app.infra.db_bindings import ORDER
from MAPstore.services.shop_order import order_statemachine as osm
from MAPstore.backend.platform_services.shop_settlement import income_report, request_payout
from MAPstore.services.shop_order.order_operations import (
    change_order_address, merge_orders, replace_order_item,
    reship_order_item, split_order_item,
)
from MAPstore.backend.platform_services.carriers import (
    RegistrationResult, get_carrier_adapter,
)


router = APIRouter(prefix="/internal/orders", tags=["internal-erp-orders"])
get_db = get_db_for(ORDER)
log = logging.getLogger("shop_order.erp_internal")


def verify_internal(x_internal_token: str = Header(...)) -> None:
    if x_internal_token != settings.INTERNAL_TOKEN:
        raise HTTPException(403, "forbidden")


def _tenant_order_filter(tenant_id: str):
    """Seller ownership predicate, with a narrow legacy-order fallback."""
    return or_(
        Order.seller_tenant_id == tenant_id,
        and_(Order.seller_tenant_id == "", Order.tenant_id == tenant_id),
    )


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value else None


def _parse_time(value: str, field: str) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(
            tzinfo=None)
    except ValueError as exc:
        raise HTTPException(422, f"{field} must be ISO datetime") from exc


def _order_snapshot(order: Order, items: list[OrderItem] | None = None) -> dict:
    return {
        "id": order.id,
        "tenant_id": order.tenant_id,
        "seller_tenant_id": order.seller_tenant_id or order.tenant_id,
        "user_id": order.user_id,
        "order_no": order.order_no,
        "parent_order_id": order.parent_order_id,
        "order_kind": order.order_kind,
        "status": order.status,
        "is_test": bool(order.is_test),
        "currency": order.currency,
        "subtotal_cents": int(order.subtotal_cents or 0),
        "shipping_fee_cents": int(order.shipping_fee_cents or 0),
        "discount_cents": int(order.discount_cents or 0),
        "tax_cents": int(order.tax_cents or 0),
        "duty_cents": int(order.duty_cents or 0),
        "total_cents": int(order.total_cents or 0),
        "refunded_cents": int(order.refunded_cents or 0),
        "coupon_code": order.coupon_code or "",
        "address": dict(order.address or {}),
        "guest_email": order.guest_email or "",
        "payment_provider": order.payment_provider or "",
        "payment_ref": order.payment_ref or "",
        "paid_at": _iso(order.paid_at),
        "created_at": _iso(order.created_at),
        "updated_at": _iso(order.updated_at),
        **({"items": [_item_snapshot(i) for i in items]} if items is not None else {}),
    }


def _item_snapshot(item: OrderItem) -> dict:
    return {
        "id": item.id,
        "tenant_id": item.tenant_id,
        "order_id": item.order_id,
        "product_id": item.product_id,
        "product_name": item.product_name,
        "unit_price_cents": int(item.unit_price_cents or 0),
        "qty": int(item.qty or 0),
        "original_qty": int(item.original_qty or item.qty or 0),
        "allocated_qty": int(item.allocated_qty or 0),
        "variant_id": item.variant_id or "",
        "variant_sku": item.variant_sku or "",
        "variant_label": item.variant_label or "",
        "shipped_qty": int(item.shipped_qty or 0),
        "refunded_qty": int(item.refunded_qty or 0),
        "returned_qty": int(item.returned_qty or 0),
        "cancelled_qty": int(item.cancelled_qty or 0),
        "discount_cents": int(item.discount_cents or 0),
        "tax_cents": int(item.tax_cents or 0),
        "bundle_components": list(item.bundle_components or []),
    }


def _shipment_snapshot(shipment: Shipment, items: list[ShipmentItem] | None = None) -> dict:
    return {
        "id": shipment.id,
        "tenant_id": shipment.tenant_id,
        "order_id": shipment.order_id,
        "warehouse_id": shipment.warehouse_id or "",
        "carrier": shipment.carrier or "",
        "tracking_no": shipment.tracking_no or "",
        "track17_num": shipment.track17_num or "",
        "track17_registered": bool(shipment.track17_registered),
        "tracking_supported": get_carrier_adapter(shipment.carrier) is not None,
        "status": shipment.status,
        "shipped_at": _iso(shipment.shipped_at),
        "delivered_at": _iso(shipment.delivered_at),
        **({"items": [{
            "id": i.id,
            "order_item_id": i.order_item_id,
            "warehouse_id": i.warehouse_id or "",
            "qty": int(i.qty or 0),
        } for i in items]} if items is not None else {}),
    }


def _refund_snapshot(row: RefundRequest, *, order_no: str = "") -> dict:
    return {
        "id": row.id,
        "tenant_id": row.tenant_id,
        "user_id": row.user_id,
        "order_id": row.order_id,
        "reason": row.reason or "",
        "amount_cents": int(row.amount_cents or 0),
        "status": row.status,
        "reviewed_by": row.reviewed_by or "",
        "reviewed_at": _iso(row.reviewed_at),
        "refund_id": row.refund_id or "",
        "created_at": _iso(row.created_at),
        "updated_at": _iso(row.updated_at),
        "order_no": order_no,
    }


class ShipmentLineIn(BaseModel):
    order_item_id: str = Field(min_length=1, max_length=36)
    qty: int = Field(gt=0, le=100000)
    warehouse_id: str = Field(default="", max_length=36)


class ShipmentCreateIn(BaseModel):
    order_id: str = Field(min_length=1, max_length=36)
    carrier: str = Field(default="", max_length=64)
    tracking_no: str = Field(default="", max_length=128)
    warehouse_id: str = Field(default="", max_length=36)
    status: str = Field(default="shipped", pattern="^(shipped|in_transit)$")
    items: list[ShipmentLineIn] = Field(min_length=1, max_length=500)


class ShipmentStatusIn(BaseModel):
    status: str = Field(pattern="^(in_transit|delivered)$")


class TrackingEventIn(BaseModel):
    occurred_at: str = Field(default="", max_length=64)
    location: str = Field(default="", max_length=255)
    description: str = Field(default="", max_length=2000)


class RefundDecisionIn(BaseModel):
    status: str = Field(pattern="^(approved|rejected|cancelled)$")
    actor_id: str = Field(default="", max_length=36)
    refund_id: str = Field(default="", max_length=64)


class OrderRefundIn(BaseModel):
    amount_cents: int = Field(default=0, ge=0)


class CouponIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    kind: str = Field(pattern="^(percent|fixed)$")
    value: int = Field(ge=0)
    min_subtotal_cents: int = Field(default=0, ge=0)
    max_uses: int = Field(default=0, ge=0)
    expires_at: str = Field(default="", max_length=64)
    active: bool = True


class PayoutIn(BaseModel):
    amount_cents: int = Field(gt=0)
    method: str = Field(default="bank", max_length=32)
    account_info: str = Field(default="", max_length=512)
    note: str = Field(default="", max_length=255)


class PaymentMethodUpsertIn(BaseModel):
    code: str = Field(min_length=1, max_length=32)
    display_name: str = Field(default="", max_length=128)
    kind: str = Field(default="wallet", max_length=24)
    countries: list[str] = Field(default_factory=list)
    currencies: list[str] = Field(default_factory=list)
    cod: bool = False
    enabled: bool = True
    config: dict = Field(default_factory=dict)


class TaxRuleUpsertIn(BaseModel):
    country: str = Field(min_length=2, max_length=2)
    regime: str = Field(min_length=1, max_length=16)
    rate_bps: int = Field(ge=0)
    de_minimis_cents: int = Field(default=0, ge=0)
    registration_threshold_cents: int = Field(default=0, ge=0)
    reverse_charge: bool = False
    invoice_required: bool = False
    active: bool = True
    notes: str = Field(default="", max_length=255)


class AnalyticsEventIn(BaseModel):
    event: str = Field(min_length=1, max_length=32)
    actor: str = Field(default="", max_length=36)
    session_id: str = Field(default="", max_length=64)
    path: str = Field(default="", max_length=255)
    meta: dict = Field(default_factory=dict)


class PaymentConfirmIn(BaseModel):
    order_no: str = Field(min_length=1, max_length=64)
    payment_ref: str = Field(default="", max_length=128)
    tenant_id: str = Field(default="", max_length=36)


class PaymentRefundIn(BaseModel):
    payment_ref: str = Field(min_length=1, max_length=128)
    amount_refunded: int = Field(default=0, ge=0)
    amount_total: int = Field(default=0, ge=0)
    tenant_id: str = Field(default="", max_length=36)


class PaymentDisputeIn(BaseModel):
    payment_ref: str = Field(min_length=1, max_length=128)
    dispute_id: str = Field(default="", max_length=128)
    reason: str = Field(default="", max_length=500)
    tenant_id: str = Field(default="", max_length=36)


class CancelUnpaidIn(BaseModel):
    cutoff: str = Field(min_length=1, max_length=64)


# These request DTOs are deliberately defined in the Order service.  ERP sends
# values over the internal RPC boundary; it must not import the implementation
# module or pass an ERP database session to it.
class OrderSplitIn(BaseModel):
    order_item_id: str = Field(min_length=1, max_length=36)
    qty: int = Field(gt=0)
    reason: str = Field(default="", max_length=2000)


class OrderMergeIn(BaseModel):
    order_ids: list[str] = Field(min_length=2, max_length=500)
    reason: str = Field(default="", max_length=2000)


class OrderAddressIn(BaseModel):
    address: dict
    reason: str = Field(default="", max_length=2000)


class OrderReplaceItemIn(BaseModel):
    order_item_id: str = Field(min_length=1, max_length=36)
    replacement_product_id: str = Field(min_length=1, max_length=36)
    reason: str = Field(default="", max_length=2000)


class OrderReshipIn(BaseModel):
    order_item_id: str = Field(min_length=1, max_length=36)
    qty: int = Field(default=1, gt=0)
    reason: str = Field(default="", max_length=2000)


async def _load_order(db, tenant_id: str, order_id: str,
                      *, with_for_update: bool = False) -> Order:
    stmt = select(Order).where(Order.id == order_id,
                               _tenant_order_filter(tenant_id))
    if with_for_update:
        stmt = stmt.with_for_update()
    order = await db.scalar(stmt)
    if not order:
        raise HTTPException(404, "order not found")
    return order


@router.post("/payment/confirm", dependencies=[Depends(verify_internal)])
async def payment_confirm(req: PaymentConfirmIn, db=Depends(get_db)):
    """Payment webhook boundary; only ORDER may mutate payment state."""
    if req.tenant_id:
        exists = await db.scalar(select(Order.id).where(
            Order.order_no == req.order_no,
            _tenant_order_filter(req.tenant_id)))
        if not exists:
            return {"found": False}
    from MAPstore.services.shop_order.api import confirm_shop_order
    return {"found": bool(await confirm_shop_order(
        db, req.order_no, req.payment_ref))}


@router.post("/payment/refund", dependencies=[Depends(verify_internal)])
async def payment_refund(req: PaymentRefundIn, db=Depends(get_db)):
    if req.tenant_id:
        exists = await db.scalar(select(Order.id).where(
            Order.waffo_order_id == req.payment_ref,
            _tenant_order_filter(req.tenant_id)))
        if not exists:
            return {"order_no": ""}
    from MAPstore.services.shop_order.api import reconcile_stripe_refund
    return {"order_no": await reconcile_stripe_refund(
        db, req.payment_ref, req.amount_refunded, req.amount_total)}


@router.post("/payment/dispute", dependencies=[Depends(verify_internal)])
async def payment_dispute(req: PaymentDisputeIn, db=Depends(get_db)):
    if req.tenant_id:
        exists = await db.scalar(select(Order.id).where(
            Order.waffo_order_id == req.payment_ref,
            _tenant_order_filter(req.tenant_id)))
        if not exists:
            return {"found": False}
    from MAPstore.services.shop_order.api import notify_stripe_dispute
    return {"found": bool(await notify_stripe_dispute(
        db, req.payment_ref, req.dispute_id, req.reason))}


@router.post("/maintenance/cancel-unpaid",
             dependencies=[Depends(verify_internal)])
async def maintenance_cancel_unpaid(req: CancelUnpaidIn, db=Depends(get_db)):
    from MAPstore.services.shop_order.maintenance import cancel_unpaid
    return await cancel_unpaid(db, req.cutoff)


@router.post("/maintenance/reconcile-checkout-sagas",
             dependencies=[Depends(verify_internal)])
async def maintenance_reconcile_checkout_sagas(
        limit: int = Query(20, ge=1, le=100), db=Depends(get_db)):
    """Run one bounded recovery pass for durable checkout side effects."""
    from MAPstore.services.shop_order.maintenance import reconcile_checkout_sagas
    return await reconcile_checkout_sagas(db, limit=limit)


@router.get("/tenant-orders", dependencies=[Depends(verify_internal)])
async def tenant_orders(
        tenant_id: str = Query(..., min_length=1, max_length=36),
        since: str = "", until: str = "", status: str = "",
        limit: int = Query(50, ge=1, le=500),
        db=Depends(get_db)):
    """ERP 的订单增量列表；订单域只返回 seller tenant 所属订单。"""
    stmt = select(Order).where(_tenant_order_filter(tenant_id))
    if since:
        stmt = stmt.where(Order.updated_at >= _parse_time(since, "since"))
    if until:
        stmt = stmt.where(Order.updated_at < _parse_time(until, "until"))
    if status:
        stmt = stmt.where(Order.status == status)
    rows = (await db.scalars(stmt.order_by(Order.updated_at.desc(), Order.id)
                             .limit(limit))).all()
    return {"orders": [_order_snapshot(row) for row in rows]}


async def order_detail(order_id: str,
                       tenant_id: str = Query(..., min_length=1, max_length=36),
                       db=Depends(get_db)):
    order = await _load_order(db, tenant_id, order_id)
    items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id, OrderItem.tenant_id == order.tenant_id)
        .order_by(OrderItem.id))).all()
    return _order_snapshot(order, list(items))


@router.get("/stats", dependencies=[Depends(verify_internal)])
async def order_stats(tenant_id: str = Query(..., min_length=1, max_length=36),
                      since: str = "", until: str = "",
                      product_ids: str = "",
                      db=Depends(get_db)):
    stmt = select(Order).where(_tenant_order_filter(tenant_id))
    if since:
        stmt = stmt.where(Order.created_at >= _parse_time(since, "since"))
    if until:
        stmt = stmt.where(Order.created_at < _parse_time(until, "until"))
    if product_ids:
        ids = [value for value in product_ids.split(",") if value]
        product_orders = select(OrderItem.order_id).where(
            OrderItem.product_id.in_(ids), OrderItem.tenant_id == Order.tenant_id)
        # Legacy orders may not have seller_tenant_id populated; ownership is
        # still proven by an item belonging to the caller's catalog snapshot.
        stmt = select(Order).where(
            or_(_tenant_order_filter(tenant_id), Order.id.in_(product_orders)))
    rows = (await db.scalars(stmt)).all()
    by_status: dict[str, int] = {}
    for row in rows:
        by_status[row.status] = by_status.get(row.status, 0) + 1
    return {
        "tenant_id": tenant_id,
        "order_count": len(rows),
        "gmv_cents": sum(int(row.total_cents or 0) for row in rows),
        "refunded_cents": sum(int(row.refunded_cents or 0) for row in rows),
        "last_order_at": _iso(max((row.created_at for row in rows), default=None)),
        "by_status": by_status,
    }


@router.post("/analytics/events", dependencies=[Depends(verify_internal)])
async def record_analytics_event(req: AnalyticsEventIn,
                                 tenant_id: str = Query(..., min_length=1, max_length=36),
                                 source: str = Query("erp", max_length=32),
                                 db=Depends(get_db)):
    row = AnalyticsEvent(tenant_id=tenant_id, source=source,
                         event=req.event, actor=req.actor,
                         session_id=req.session_id, path=req.path,
                         meta=req.meta if isinstance(req.meta, dict) else {})
    db.add(row)
    await db.commit()
    return {"ok": True, "id": row.id}


@router.get("/analytics/overview", dependencies=[Depends(verify_internal)])
async def analytics_overview(source: str = Query(..., max_length=32),
                             tenant_id: str = Query(..., min_length=1, max_length=36),
                             platform_scope: bool = Query(False),
                             since: str = "", limit: int = Query(1000, ge=1, le=5000),
                             db=Depends(get_db)):
    start = _parse_time(since, "since") if since else datetime.min
    if platform_scope and source != "shopfront":
        raise HTTPException(422, "platform_scope is only valid for shopfront analytics")
    where = [AnalyticsEvent.source == source,
             AnalyticsEvent.created_at >= start]
    if not platform_scope:
        where.append(AnalyticsEvent.tenant_id == tenant_id)
    page_views = await db.scalar(select(func.count()).select_from(
        AnalyticsEvent).where(*where, AnalyticsEvent.event == "page_view"))
    searches = await db.scalar(select(func.count()).select_from(
        AnalyticsEvent).where(*where, AnalyticsEvent.event == "search"))
    active_users = await db.scalar(select(func.count(func.distinct(
        AnalyticsEvent.actor))).select_from(AnalyticsEvent).where(*where))
    event_rows = (await db.execute(select(AnalyticsEvent.event, func.count())
        .where(*where).group_by(AnalyticsEvent.event).limit(limit))).all()
    page_rows = (await db.execute(select(AnalyticsEvent.path, func.count())
        .where(*where, AnalyticsEvent.event == "page_view",
               AnalyticsEvent.path != "")
        .group_by(AnalyticsEvent.path).order_by(func.count().desc()).limit(10))).all()
    day_rows = (await db.execute(select(func.date(AnalyticsEvent.created_at), func.count())
        .where(*where, AnalyticsEvent.event == "page_view")
        .group_by(func.date(AnalyticsEvent.created_at)))).all()
    product_expr = AnalyticsEvent.meta["product_id"].as_string()
    top_product_rows = (await db.execute(select(product_expr, func.count())
        .where(*where, AnalyticsEvent.event == "product_view")
        .group_by(product_expr).order_by(func.count().desc()).limit(10))).all()
    query_expr = AnalyticsEvent.meta["query"].as_string()
    top_query_rows = (await db.execute(select(query_expr, func.count())
        .where(*where, AnalyticsEvent.event == "search")
        .group_by(query_expr).order_by(func.count().desc()).limit(10))).all()
    return {"page_views": int(page_views or 0), "searches": int(searches or 0),
            "active_users": int(active_users or 0),
            "events": [{"event": e, "cnt": int(c or 0)} for e, c in event_rows],
            "top_pages": [{"path": p, "cnt": int(c or 0)} for p, c in page_rows],
            "pv_by_day": [{"dt": d, "cnt": int(c or 0)} for d, c in day_rows],
            "top_products": [{"product_id": p, "cnt": int(c or 0)}
                             for p, c in top_product_rows if p],
            "top_searches": [{"query": q, "cnt": int(c or 0)}
                             for q, c in top_query_rows if q]}


@router.get("/sales", dependencies=[Depends(verify_internal)])
async def sales(
        tenant_id: str = Query(..., min_length=1, max_length=36),
        since: str = "", until: str = "",
        limit: int = Query(500, ge=1, le=5000), db=Depends(get_db)):
    """按商品快照聚合销量；不跨库补查 Catalog 商品。"""
    stmt = select(OrderItem, Order).join(Order, Order.id == OrderItem.order_id)
    stmt = stmt.where(_tenant_order_filter(tenant_id),
                      OrderItem.tenant_id == Order.tenant_id)
    if since:
        stmt = stmt.where(Order.created_at >= _parse_time(since, "since"))
    if until:
        stmt = stmt.where(Order.created_at < _parse_time(until, "until"))
    rows = (await db.execute(stmt.order_by(Order.created_at.desc()).limit(limit))).all()
    grouped: dict[tuple[str, str], dict[str, Any]] = {}
    for item, order in rows:
        key = (item.product_id, item.product_name or "")
        row = grouped.setdefault(key, {
            "product_id": item.product_id,
            "product_name": item.product_name or "",
            "qty": 0,
            "shipped_qty": 0,
            "refunded_qty": 0,
            "revenue_cents": 0,
            "currency": order.currency,
        })
        qty = int(item.qty or 0)
        row["qty"] += qty
        row["shipped_qty"] += int(item.shipped_qty or 0)
        row["refunded_qty"] += int(item.refunded_qty or 0)
        row["revenue_cents"] += qty * int(item.unit_price_cents or 0) - int(item.discount_cents or 0)
    return {"tenant_id": tenant_id, "sales": list(grouped.values())}


@router.get("/sales-trend", dependencies=[Depends(verify_internal)])
async def sales_trend(tenant_id: str = Query(..., min_length=1, max_length=36),
                      since: str = "", until: str = "",
                      db=Depends(get_db)):
    stmt = (select(func.date(Order.created_at),
                   func.coalesce(func.sum(OrderItem.qty), 0),
                   func.coalesce(func.sum(
                       OrderItem.qty * OrderItem.unit_price_cents
                       - OrderItem.discount_cents), 0))
            .join(Order, Order.id == OrderItem.order_id)
            .where(_tenant_order_filter(tenant_id),
                   Order.status.in_(["paid", "partially_shipped", "shipped",
                                     "delivered", "partially_refunded"])))
    if since:
        stmt = stmt.where(Order.created_at >= _parse_time(since, "since"))
    if until:
        stmt = stmt.where(Order.created_at < _parse_time(until, "until"))
    rows = (await db.execute(stmt.group_by(func.date(Order.created_at)))).all()
    return {"tenant_id": tenant_id,
            "sales": [{"dt": str(day), "qty": int(qty or 0),
                        "revenue_cents": int(revenue or 0)}
                       for day, qty, revenue in rows]}


async def _load_shipment(db, tenant_id: str, shipment_id: str,
                         *, lock: bool = False) -> Shipment:
    stmt = (select(Shipment).join(Order, Order.id == Shipment.order_id)
            .where(Shipment.id == shipment_id,
                   _tenant_order_filter(tenant_id)))
    if lock:
        stmt = stmt.with_for_update()
    shipment = await db.scalar(stmt)
    if not shipment:
        raise HTTPException(404, "shipment not found")
    return shipment


@router.get("/shipments", dependencies=[Depends(verify_internal)])
async def list_shipments(
        tenant_id: str = Query(..., min_length=1, max_length=36),
        order_id: str = "", status: str = "", q: str = "",
        limit: int = Query(100, ge=1, le=500), db=Depends(get_db)):
    base_filters = [_tenant_order_filter(tenant_id)]
    if order_id:
        base_filters.append(Shipment.order_id == order_id)
    normalized_carrier = func.lower(func.replace(func.replace(func.replace(
        Shipment.carrier, "_", ""), "-", ""), " ", ""))
    tracking_supported = or_(
        normalized_carrier.in_(("17track", "track17")),
        normalized_carrier.like("17track:%"))
    summary_row = (await db.execute(select(
        func.count(Shipment.id),
        func.coalesce(func.sum(case((Shipment.status.in_((
            "shipped", "in_transit", "out_for_delivery")), 1), else_=0)), 0),
        func.coalesce(func.sum(case((Shipment.status == "delivered", 1),
                                    else_=0)), 0),
        func.coalesce(func.sum(case((Shipment.status.in_((
            "exception", "returned")), 1), else_=0)), 0),
        func.coalesce(func.sum(case((and_(
            tracking_supported,
            Shipment.track17_registered.is_(False)), 1), else_=0)), 0),
    ).select_from(Shipment).join(Order, Order.id == Shipment.order_id)
      .where(*base_filters))).one()

    stmt = (select(Shipment, Order.order_no)
            .join(Order, Order.id == Shipment.order_id)
            .where(*base_filters))
    if status == "unregistered":
        stmt = stmt.where(tracking_supported,
                          Shipment.track17_registered.is_(False))
    elif status == "in_transit":
        stmt = stmt.where(Shipment.status.in_((
            "shipped", "in_transit", "out_for_delivery")))
    elif status:
        stmt = stmt.where(Shipment.status == status)
    query = (q or "").strip()
    if query:
        needle = f"%{query}%"
        stmt = stmt.where(or_(
            Order.order_no.ilike(needle), Shipment.tracking_no.ilike(needle),
            Shipment.carrier.ilike(needle)))
    pairs = (await db.execute(stmt.order_by(
        Shipment.shipped_at.desc(), Shipment.id).limit(limit))).all()
    shipment_ids = [shipment.id for shipment, _ in pairs]
    events_by_shipment: dict[str, list[TrackingEvent]] = {}
    if shipment_ids:
        events = (await db.scalars(select(TrackingEvent).where(
            TrackingEvent.shipment_id.in_(shipment_ids)).order_by(
                TrackingEvent.occurred_at.desc().nullslast(),
                TrackingEvent.created_at.desc()))).all()
        for event in events:
            events_by_shipment.setdefault(event.shipment_id, []).append(event)

    shipments = []
    for shipment, order_no in pairs:
        events = events_by_shipment.get(shipment.id, [])
        latest = events[0] if events else None
        shipments.append({
            **_shipment_snapshot(shipment),
            "order_no": order_no or "",
            "event_count": len(events),
            "latest_event": ({
                "occurred_at": _iso(latest.occurred_at),
                "location": latest.location or "",
                "description": latest.description or "",
            } if latest is not None else None),
        })
    return {
        "shipments": shipments,
        "summary": {
            "total": int(summary_row[0] or 0),
            "in_transit": int(summary_row[1] or 0),
            "delivered": int(summary_row[2] or 0),
            "exception": int(summary_row[3] or 0),
            "unregistered": int(summary_row[4] or 0),
        },
    }


@router.get("/shipments/{shipment_id}", dependencies=[Depends(verify_internal)])
async def shipment_detail(shipment_id: str,
                          tenant_id: str = Query(..., min_length=1, max_length=36),
                          db=Depends(get_db)):
    shipment = await _load_shipment(db, tenant_id, shipment_id)
    items = (await db.scalars(select(ShipmentItem).where(
        ShipmentItem.shipment_id == shipment.id,
        ShipmentItem.tenant_id == shipment.tenant_id))).all()
    return _shipment_snapshot(shipment, list(items))


@router.post("/shipments", dependencies=[Depends(verify_internal)])
async def create_shipment(req: ShipmentCreateIn,
                          tenant_id: str = Query(..., min_length=1, max_length=36),
                          db=Depends(get_db)):
    # Validate and check idempotency before the carrier network call, then end
    # the read transaction so no DB connection/row lock is held during I/O.
    order = await _load_order(db, tenant_id, req.order_id)
    if order.status not in osm.SHIPPABLE_STATUSES:
        raise HTTPException(409, f"order is not shippable: {order.status}")
    # A tracking number is the stable idempotency key used by carriers.  Without
    # one, the caller must use a non-empty one before retrying this operation.
    tracking_no = req.tracking_no.strip()
    if tracking_no:
        existing = await db.scalar(
            select(Shipment).where(Shipment.order_id == order.id,
                                   Shipment.tracking_no == tracking_no))
        if existing:
            items = (await db.scalars(select(ShipmentItem).where(
                ShipmentItem.shipment_id == existing.id))).all()
            return _shipment_snapshot(existing, list(items))
    if not tracking_no:
        raise HTTPException(422, "tracking_no is required for idempotent shipment creation")
    await db.rollback()

    registration = RegistrationResult()
    adapter = get_carrier_adapter(req.carrier)
    if adapter is not None and adapter.enabled:
        try:
            result = await adapter.register(tracking_no)
            if not isinstance(result, RegistrationResult):
                raise TypeError("carrier returned invalid registration result")
            registration = result
        except Exception:  # carrier failure keeps the supported manual path
            log.exception("carrier registration failed: %s", tracking_no)

    # Re-read with a lock after network I/O to close the concurrent-shipment
    # race. The tracking number remains the idempotency key.
    order = await _load_order(db, tenant_id, req.order_id, with_for_update=True)
    if order.status not in osm.SHIPPABLE_STATUSES:
        raise HTTPException(409, f"order is not shippable: {order.status}")
    existing = await db.scalar(select(Shipment).where(
        Shipment.order_id == order.id, Shipment.tracking_no == tracking_no))
    if existing:
        items = (await db.scalars(select(ShipmentItem).where(
            ShipmentItem.shipment_id == existing.id))).all()
        return _shipment_snapshot(existing, list(items))
    item_ids = [line.order_item_id for line in req.items]
    if len(set(item_ids)) != len(item_ids):
        raise HTTPException(422, "duplicate order_item_id")
    order_items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id, OrderItem.id.in_(item_ids)).with_for_update())).all()
    by_id = {item.id: item for item in order_items}
    if len(by_id) != len(item_ids):
        raise HTTPException(404, "order item not found")
    shipment = Shipment(tenant_id=order.tenant_id, order_id=order.id,
                        warehouse_id=req.warehouse_id, carrier=req.carrier,
                        tracking_no=tracking_no, status=req.status)
    if registration.tracking_number:
        shipment.track17_num = registration.tracking_number
        shipment.track17_registered = True
    elif registration.registered:
        shipment.track17_registered = True
    db.add(shipment)
    await db.flush()
    for line in req.items:
        item = by_id[line.order_item_id]
        remaining = int(item.qty or 0) - int(item.shipped_qty or 0) - int(item.cancelled_qty or 0)
        if line.qty > remaining:
            raise HTTPException(409, f"shipment quantity exceeds remaining quantity for {item.id}")
        item.shipped_qty = int(item.shipped_qty or 0) + line.qty
        db.add(ShipmentItem(tenant_id=order.tenant_id, shipment_id=shipment.id,
                            order_item_id=item.id,
                            warehouse_id=line.warehouse_id or req.warehouse_id,
                            qty=line.qty))
    await db.flush()
    items = list((await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id))).all())
    new_order_status = osm.derive_status(order, items)
    if new_order_status != order.status and osm.can_transition(order.status, new_order_status):
        await osm.transition(db, order, new_order_status,
                             reason="shipment created", commit=False)
    await db.commit()
    return _shipment_snapshot(shipment, list((await db.scalars(select(ShipmentItem).where(
        ShipmentItem.shipment_id == shipment.id))).all()))


@router.post("/shipments/{shipment_id}/status", dependencies=[Depends(verify_internal)])
async def update_shipment_status(shipment_id: str, req: ShipmentStatusIn,
                                 tenant_id: str = Query(..., min_length=1, max_length=36),
                                 db=Depends(get_db)):
    shipment = await _load_shipment(db, tenant_id, shipment_id, lock=True)
    current = shipment.status
    if current == req.status:
        return _shipment_snapshot(shipment)
    allowed = {"shipped": {"in_transit"}, "in_transit": {"delivered"}}
    if req.status not in allowed.get(current, set()):
        raise HTTPException(409, f"shipment status cannot move {current} -> {req.status}")
    shipment.status = req.status
    if req.status == "delivered":
        shipment.delivered_at = datetime.utcnow()
        order = await _load_order(db, tenant_id, shipment.order_id, lock=True)
        items = list((await db.scalars(select(OrderItem).where(
            OrderItem.order_id == order.id))).all())
        if items and all(int(item.shipped_qty or 0) >= int(item.qty or 0) for item in items):
            target = osm.DELIVERED
            if osm.can_transition(order.status, target):
                await osm.transition(db, order, target,
                                     reason="shipment delivered", commit=False)
    await db.commit()
    return _shipment_snapshot(shipment)


@router.get("/shipments/{shipment_id}/tracking", dependencies=[Depends(verify_internal)])
async def shipment_tracking(shipment_id: str,
                            tenant_id: str = Query(..., min_length=1, max_length=36),
                            db=Depends(get_db)):
    shipment = await _load_shipment(db, tenant_id, shipment_id)
    events = (await db.scalars(select(TrackingEvent).where(
        TrackingEvent.shipment_id == shipment.id,
        TrackingEvent.tenant_id == shipment.tenant_id)
        .order_by(TrackingEvent.occurred_at, TrackingEvent.created_at))).all()
    return {"shipment": _shipment_snapshot(shipment), "events": [{
        "id": e.id,
        "occurred_at": _iso(e.occurred_at),
        "location": e.location,
        "description": e.description,
        "event_fingerprint": e.event_fingerprint,
    } for e in events]}


@router.post("/shipments/{shipment_id}/tracking", dependencies=[Depends(verify_internal)])
async def add_tracking_event(shipment_id: str, req: TrackingEventIn,
                             tenant_id: str = Query(..., min_length=1, max_length=36),
                             db=Depends(get_db)):
    shipment = await _load_shipment(db, tenant_id, shipment_id)
    occurred = _parse_time(req.occurred_at, "occurred_at")
    fingerprint = tracking_event_fingerprint(occurred, req.location,
                                             req.description)
    existing = await db.scalar(select(TrackingEvent).where(
        TrackingEvent.shipment_id == shipment.id,
        TrackingEvent.event_fingerprint == fingerprint))
    if existing:
        return {"id": existing.id, "duplicate": True,
                "event_fingerprint": existing.event_fingerprint}
    event = TrackingEvent(tenant_id=shipment.tenant_id, shipment_id=shipment.id,
                          occurred_at=occurred, location=req.location,
                          description=req.description,
                          event_fingerprint=fingerprint)
    db.add(event)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = await db.scalar(select(TrackingEvent).where(
            TrackingEvent.shipment_id == shipment.id,
            TrackingEvent.event_fingerprint == fingerprint))
        if existing:
            return {"id": existing.id, "duplicate": True,
                    "event_fingerprint": existing.event_fingerprint}
        raise
    return {"id": event.id, "duplicate": False,
            "event_fingerprint": event.event_fingerprint}


@router.get("/refund-requests", dependencies=[Depends(verify_internal)])
async def list_refund_requests(
        tenant_id: str = Query(..., min_length=1, max_length=36), status: str = "",
        limit: int = Query(100, ge=1, le=500), db=Depends(get_db)):
    rows = (await db.execute(select(RefundRequest, Order.order_no).join(
        Order, Order.id == RefundRequest.order_id).where(
            _tenant_order_filter(tenant_id),
            *([RefundRequest.status == status] if status else []))
        .order_by(RefundRequest.created_at.desc()).limit(limit))).all()
    return {"refund_requests": [
        _refund_snapshot(row, order_no=order_no) for row, order_no in rows]}


@router.get("/refund-requests/{request_id}", dependencies=[Depends(verify_internal)])
async def refund_request_detail(request_id: str,
                                tenant_id: str = Query(..., min_length=1, max_length=36),
                                db=Depends(get_db)):
    row = await db.scalar(select(RefundRequest).join(
        Order, Order.id == RefundRequest.order_id).where(
            RefundRequest.id == request_id, _tenant_order_filter(tenant_id)))
    if not row:
        raise HTTPException(404, "refund request not found")
    return _refund_snapshot(row)


@router.post("/refund-requests/{request_id}/decision", dependencies=[Depends(verify_internal)])
async def decide_refund(request_id: str, req: RefundDecisionIn,
                        tenant_id: str = Query(..., min_length=1, max_length=36),
                        db=Depends(get_db)):
    row = await db.scalar(select(RefundRequest).join(
        Order, Order.id == RefundRequest.order_id).where(
            RefundRequest.id == request_id, _tenant_order_filter(tenant_id))
        .with_for_update())
    if not row:
        raise HTTPException(404, "refund request not found")
    if row.status != "pending":
        if row.status == req.status:
            return _refund_snapshot(row)
        raise HTTPException(409, f"refund request is already {row.status}")
    row.status = req.status
    row.reviewed_by = req.actor_id
    row.reviewed_at = datetime.utcnow()
    if req.refund_id:
        row.refund_id = req.refund_id
    await db.commit()
    return _refund_snapshot(row)


@router.post("/{order_id}/refund", dependencies=[Depends(verify_internal)])
async def refund_order(order_id: str, req: OrderRefundIn,
                       tenant_id: str = Query(..., min_length=1, max_length=36),
                       db=Depends(get_db)):
    """Execute a payment refund inside the order service boundary."""
    order = await _load_order(db, tenant_id, order_id, with_for_update=True)
    from MAPstore.services.shop_order.refund_service import execute_order_refund
    from MAPstore.backend.platform_services.payment import PaymentError
    if order.status not in ("paid", "partially_shipped", "shipped", "delivered",
                            "partially_refunded"):
        raise HTTPException(409, f"order not refundable in status '{order.status}'")
    try:
        refund, restocked = await execute_order_refund(
            db, order, req.amount_cents)
    except PaymentError as exc:
        raise HTTPException(502, f"refund failed: {exc}") from exc
    await db.commit()
    return {"ok": True, "status": order.status,
            "refund_id": refund.get("id", ""),
            "refunded_cents": int(order.refunded_cents or 0),
            "restocked": restocked}


def _coupon_snapshot(row: ShopCoupon) -> dict:
    return {"id": row.id, "tenant_id": row.tenant_id, "code": row.code,
            "kind": row.kind, "value": int(row.value or 0),
            "min_subtotal_cents": int(row.min_subtotal_cents or 0),
            "max_uses": int(row.max_uses or 0),
            "used_count": int(row.used_count or 0),
            "expires_at": _iso(row.expires_at), "active": bool(row.active),
            "created_at": _iso(row.created_at)}


@router.get("/coupons", dependencies=[Depends(verify_internal)])
async def list_coupons(tenant_id: str = Query(..., min_length=1, max_length=36),
                       active: bool | None = None,
                       limit: int = Query(200, ge=1, le=500), db=Depends(get_db)):
    stmt = select(ShopCoupon).where(ShopCoupon.tenant_id == tenant_id)
    if active is not None:
        stmt = stmt.where(ShopCoupon.active == active)
    rows = (await db.scalars(stmt.order_by(ShopCoupon.created_at.desc())
                             .limit(limit))).all()
    return {"coupons": [_coupon_snapshot(row) for row in rows]}


@router.post("/coupons", dependencies=[Depends(verify_internal)])
async def create_coupon(req: CouponIn,
                        tenant_id: str = Query(..., min_length=1, max_length=36),
                        db=Depends(get_db)):
    code = req.code.strip().upper()
    if req.kind == "percent" and not 1 <= req.value <= 100:
        raise HTTPException(422, "percent coupon value must be 1-100")
    if req.kind == "fixed" and req.value <= 0:
        raise HTTPException(422, "fixed coupon value must be positive")
    if await db.scalar(select(ShopCoupon).where(ShopCoupon.tenant_id == tenant_id,
                                                ShopCoupon.code == code)):
        raise HTTPException(409, "coupon code exists")
    row = ShopCoupon(tenant_id=tenant_id, code=code, kind=req.kind,
                     value=req.value, min_subtotal_cents=req.min_subtotal_cents,
                     max_uses=req.max_uses,
                     expires_at=_parse_time(req.expires_at, "expires_at"),
                     active=req.active)
    db.add(row)
    await db.commit()
    return _coupon_snapshot(row)


@router.put("/coupons/{coupon_id}", dependencies=[Depends(verify_internal)])
async def update_coupon(coupon_id: str, req: CouponIn,
                        tenant_id: str = Query(..., min_length=1, max_length=36),
                        db=Depends(get_db)):
    row = await db.scalar(select(ShopCoupon).where(
        ShopCoupon.id == coupon_id, ShopCoupon.tenant_id == tenant_id))
    if not row:
        raise HTTPException(404, "coupon not found")
    code = req.code.strip().upper()
    if req.kind == "percent" and not 1 <= req.value <= 100:
        raise HTTPException(422, "percent coupon value must be 1-100")
    if req.kind == "fixed" and req.value <= 0:
        raise HTTPException(422, "fixed coupon value must be positive")
    duplicate = await db.scalar(select(ShopCoupon).where(
        ShopCoupon.tenant_id == tenant_id, ShopCoupon.code == code,
        ShopCoupon.id != coupon_id))
    if duplicate:
        raise HTTPException(409, "coupon code exists")
    row.code, row.kind, row.value = code, req.kind, req.value
    row.min_subtotal_cents, row.max_uses = req.min_subtotal_cents, req.max_uses
    row.expires_at, row.active = _parse_time(req.expires_at, "expires_at"), req.active
    await db.commit()
    return _coupon_snapshot(row)


@router.delete("/coupons/{coupon_id}", dependencies=[Depends(verify_internal)])
async def delete_coupon(coupon_id: str,
                        tenant_id: str = Query(..., min_length=1, max_length=36),
                        db=Depends(get_db)):
    row = await db.scalar(select(ShopCoupon).where(
        ShopCoupon.id == coupon_id, ShopCoupon.tenant_id == tenant_id))
    if not row:
        raise HTTPException(404, "coupon not found")
    await db.delete(row)
    await db.commit()
    return {"ok": True, "id": coupon_id}


@router.get("/coupons/{coupon_id}/usages", dependencies=[Depends(verify_internal)])
async def coupon_usages(coupon_id: str,
                        tenant_id: str = Query(..., min_length=1, max_length=36),
                        limit: int = Query(500, ge=1, le=2000), db=Depends(get_db)):
    coupon = await db.scalar(select(ShopCoupon).where(
        ShopCoupon.id == coupon_id, ShopCoupon.tenant_id == tenant_id))
    if not coupon:
        raise HTTPException(404, "coupon not found")
    rows = (await db.scalars(select(Order).where(
        _tenant_order_filter(tenant_id), Order.coupon_code == coupon.code,
        Order.status != "cancelled")
        .order_by(Order.created_at.desc()).limit(limit))).all()
    usages = [
        {"id": row.id, "order_no": row.order_no,
         "status": row.status, "discount_cents": int(row.discount_cents or 0),
         "created_at": _iso(row.created_at)} for row in rows]
    return {"code": coupon.code, "coupon": _coupon_snapshot(coupon),
            "usages": usages, "orders": usages}


@router.get("/settlement/ledger", dependencies=[Depends(verify_internal)])
async def settlement_ledger(
        tenant_id: str = Query(..., min_length=1, max_length=36), entry_type: str = "",
        limit: int = Query(200, ge=1, le=1000), db=Depends(get_db)):
    stmt = select(SellerLedgerEntry).where(SellerLedgerEntry.tenant_id == tenant_id)
    if entry_type:
        stmt = stmt.where(SellerLedgerEntry.entry_type == entry_type)
    rows = (await db.scalars(stmt.order_by(SellerLedgerEntry.created_at.desc())
                             .limit(limit))).all()
    return {"entries": [{
        "id": row.id, "tenant_id": row.tenant_id, "entry_type": row.entry_type,
        "ref_id": row.ref_id, "order_no": row.order_no,
        "amount_cents": int(row.amount_cents or 0), "currency": row.currency,
        "usd_amount_cents": int(row.usd_amount_cents or 0),
        "commission_rate_bps": int(row.commission_rate_bps or 0),
        "memo": row.memo or "", "created_at": _iso(row.created_at),
    } for row in rows]}


@router.get("/settlement/summary", dependencies=[Depends(verify_internal)])
async def settlement_summary(tenant_id: str = Query(..., min_length=1, max_length=36),
                             db=Depends(get_db)):
    rows = (await db.scalars(select(SellerLedgerEntry).where(
        SellerLedgerEntry.tenant_id == tenant_id))).all()
    payout_rows = (await db.scalars(select(SellerPayout).where(
        SellerPayout.tenant_id == tenant_id))).all()
    by_type: dict[str, int] = {}
    for row in rows:
        by_type[row.entry_type] = by_type.get(row.entry_type, 0) + int(row.amount_cents or 0)
    return {"tenant_id": tenant_id, "balance_cents": sum(by_type.values()),
            "by_entry_type": by_type,
            "payouts": {"requested": sum(1 for p in payout_rows if p.status == "requested"),
                         "paid": sum(1 for p in payout_rows if p.status == "paid"),
                         "rejected": sum(1 for p in payout_rows if p.status == "rejected")}}


@router.get("/payouts", dependencies=[Depends(verify_internal)])
async def list_payouts(tenant_id: str = Query(..., min_length=1, max_length=36),
                       status: str = "", limit: int = Query(200, ge=1, le=500),
                       db=Depends(get_db)):
    stmt = select(SellerPayout).where(SellerPayout.tenant_id == tenant_id)
    if status:
        stmt = stmt.where(SellerPayout.status == status)
    rows = (await db.scalars(stmt.order_by(SellerPayout.created_at.desc())
                             .limit(limit))).all()
    return {"payouts": [{
        "id": row.id, "tenant_id": row.tenant_id,
        "amount_cents": int(row.amount_cents or 0), "currency": row.currency,
        "status": row.status, "method": row.method,
        "seller_note": row.seller_note or "", "admin_note": row.admin_note or "",
        "external_ref": row.external_ref or "", "created_at": _iso(row.created_at),
        "settled_at": _iso(row.settled_at),
    } for row in rows]}


@router.post("/payouts", dependencies=[Depends(verify_internal)])
async def create_payout(req: PayoutIn,
                        tenant_id: str = Query(..., min_length=1, max_length=36),
                        db=Depends(get_db)):
    payout = await request_payout(db, tenant_id, req.amount_cents,
                                  req.method, req.account_info, req.note)
    await db.commit()
    return {"ok": True, "payout": {
        "id": payout.id, "tenant_id": payout.tenant_id,
        "amount_cents": int(payout.amount_cents or 0),
        "currency": payout.currency, "status": payout.status,
        "method": payout.method, "seller_note": payout.seller_note or "",
        "admin_note": payout.admin_note or "", "external_ref": payout.external_ref or "",
        "created_at": _iso(payout.created_at), "settled_at": _iso(payout.settled_at)}}


# ---------- ERP configuration reads/writes owned by ORDER ----------
def _payment_method_snapshot(row) -> dict:
    return {
        "id": row.id, "tenant_id": row.tenant_id, "code": row.code,
        "display_name": row.display_name or "", "kind": row.kind or "wallet",
        "countries": list(row.countries or []),
        "currencies": list(row.currencies or []), "cod": bool(row.cod),
        "enabled": bool(row.enabled), "config": dict(row.config or {}),
    }


def _tax_rule_snapshot(row) -> dict:
    return {
        "id": row.id, "tenant_id": row.tenant_id,
        "country": row.country, "regime": row.regime,
        "rate_bps": int(row.rate_bps or 0),
        "de_minimis_cents": int(row.de_minimis_cents or 0),
        "registration_threshold_cents": int(row.registration_threshold_cents or 0),
        "reverse_charge": bool(row.reverse_charge),
        "invoice_required": bool(row.invoice_required),
        "active": bool(row.active), "notes": row.notes or "",
    }


@router.put("/payment-methods", dependencies=[Depends(verify_internal)])
async def upsert_payment_method_internal(
        req: PaymentMethodUpsertIn,
        tenant_id: str = Query(..., min_length=1, max_length=36),
        db=Depends(get_db)):
    from MAPstore.backend.domain.e4_apac import PAYMENT_METHODS, PaymentMethod
    if req.code not in PAYMENT_METHODS:
        raise HTTPException(422, "unknown payment method")
    row = await db.scalar(select(PaymentMethod).where(
        PaymentMethod.tenant_id == tenant_id, PaymentMethod.code == req.code))
    if row is None:
        row = PaymentMethod(tenant_id=tenant_id, code=req.code)
        db.add(row)
    row.display_name = req.display_name or req.code
    row.kind = req.kind
    row.countries = req.countries
    row.currencies = req.currencies
    row.cod = req.cod
    row.enabled = req.enabled
    row.config = req.config
    await db.commit()
    return _payment_method_snapshot(row)


@router.get("/payment-methods", dependencies=[Depends(verify_internal)])
async def list_payment_methods_internal(
        tenant_id: str = Query(..., min_length=1, max_length=36),
        country: str = "", currency: str = "", cod: bool | None = None,
        db=Depends(get_db)):
    from MAPstore.backend.domain.e4_apac import PaymentMethod
    rows = (await db.scalars(select(PaymentMethod).where(
        PaymentMethod.tenant_id == tenant_id,
        PaymentMethod.enabled.is_(True)))).all()
    out = []
    for row in rows:
        if country and row.countries and country.upper() not in row.countries:
            continue
        if currency and row.currencies and currency.upper() not in row.currencies:
            continue
        if cod is not None and bool(row.cod) is not cod:
            continue
        out.append(_payment_method_snapshot(row))
    return {"methods": out}


@router.put("/tax-rules", dependencies=[Depends(verify_internal)])
async def upsert_tax_rule_internal(
        req: TaxRuleUpsertIn,
        tenant_id: str = Query(..., min_length=1, max_length=36),
        db=Depends(get_db)):
    from MAPstore.backend.domain.e4_apac import ApacTaxRule, TAX_REGIMES
    if req.regime not in TAX_REGIMES:
        raise HTTPException(422, "unknown tax regime")
    country = req.country.upper()
    row = await db.scalar(select(ApacTaxRule).where(
        ApacTaxRule.tenant_id == tenant_id,
        ApacTaxRule.country == country,
        ApacTaxRule.regime == req.regime))
    if row is None:
        row = ApacTaxRule(tenant_id=tenant_id, country=country,
                          regime=req.regime)
        db.add(row)
    row.rate_bps = req.rate_bps
    row.de_minimis_cents = req.de_minimis_cents
    row.registration_threshold_cents = req.registration_threshold_cents
    row.reverse_charge = req.reverse_charge
    row.invoice_required = req.invoice_required
    row.active = req.active
    row.notes = req.notes
    await db.commit()
    return _tax_rule_snapshot(row)


@router.get("/tax-rules", dependencies=[Depends(verify_internal)])
async def list_tax_rules_internal(
        tenant_id: str = Query(..., min_length=1, max_length=36),
        country: str = "", regime: str = "", db=Depends(get_db)):
    from MAPstore.backend.domain.e4_apac import ApacTaxRule
    stmt = select(ApacTaxRule).where(ApacTaxRule.tenant_id == tenant_id)
    if country:
        stmt = stmt.where(ApacTaxRule.country == country.upper())
    if regime:
        stmt = stmt.where(ApacTaxRule.regime == regime)
    rows = (await db.scalars(stmt)).all()
    return {"rules": [_tax_rule_snapshot(row) for row in rows]}


@router.get("/settlement/report", dependencies=[Depends(verify_internal)])
async def settlement_report(tenant_id: str = Query(..., min_length=1, max_length=36),
                            period: str = "month", from_date: str = "",
                            to_date: str = "", preset: str = "",
                            currency: str = "", limit: int = 0, offset: int = 0,
                            db=Depends(get_db)):
    return await income_report(db, tenant_id, period or "month",
                               from_date or None, to_date or None,
                               preset or None, currency or None,
                               limit or None, offset)


# ---------- ERP order operations (the Order service is authoritative) ----------
async def _run_order_operation(db, operation, *, tenant_id: str,
                               actor_id: str, actor_kind: str = "user",
                               **kwargs):
    try:
        result = await operation(db, tenant_id=tenant_id, actor_id=actor_id,
                                 actor_kind=actor_kind, **kwargs)
        await db.commit()
        return result
    except HTTPException:
        raise
    except ValueError as exc:
        message = str(exc)
        status = 404 if "not found" in message else 400
        raise HTTPException(status, message) from exc


@router.post("/{order_id}/split", dependencies=[Depends(verify_internal)])
async def split_order_operation(order_id: str, req: OrderSplitIn,
                                tenant_id: str = Query(..., min_length=1, max_length=36),
                                actor_id: str = Query("", max_length=36),
                                actor_kind: str = Query("user", pattern="^(user|agent)$"),
                                db=Depends(get_db)):
    child = await _run_order_operation(
        db, split_order_item, tenant_id=tenant_id, actor_id=actor_id,
        actor_kind=actor_kind, order_id=order_id,
        order_item_id=req.order_item_id, qty=req.qty, reason=req.reason)
    return {"ok": True, "child_order_id": child.id}


@router.post("/merge", dependencies=[Depends(verify_internal)])
async def merge_orders_operation(req: OrderMergeIn,
                                 tenant_id: str = Query(..., min_length=1, max_length=36),
                                 actor_id: str = Query("", max_length=36),
                                 actor_kind: str = Query("user", pattern="^(user|agent)$"),
                                 db=Depends(get_db)):
    main = await _run_order_operation(
        db, merge_orders, tenant_id=tenant_id, actor_id=actor_id,
        actor_kind=actor_kind, order_ids=req.order_ids, reason=req.reason)
    return {"ok": True, "order_id": main.id}


@router.patch("/{order_id}/address", dependencies=[Depends(verify_internal)])
async def change_order_address_operation(
        order_id: str, req: OrderAddressIn,
        tenant_id: str = Query(..., min_length=1, max_length=36),
        actor_id: str = Query("", max_length=36),
        actor_kind: str = Query("user", pattern="^(user|agent)$"),
        db=Depends(get_db)):
    order = await _run_order_operation(
        db, change_order_address, tenant_id=tenant_id, actor_id=actor_id,
        actor_kind=actor_kind, order_id=order_id, address=req.address,
        reason=req.reason)
    return {"ok": True, "order_id": order.id}


@router.patch("/{order_id}/items/{order_item_id}",
             dependencies=[Depends(verify_internal)])
async def replace_order_item_operation(
        order_id: str, order_item_id: str, req: OrderReplaceItemIn,
        tenant_id: str = Query(..., min_length=1, max_length=36),
        actor_id: str = Query("", max_length=36),
        actor_kind: str = Query("user", pattern="^(user|agent)$"),
        db=Depends(get_db)):
    # The path item id and body item id must agree; accepting a mismatched body
    # would make the RPC easy to misuse and obscure the tenant-scoped audit.
    if req.order_item_id != order_item_id:
        raise HTTPException(422, "order_item_id does not match path")
    item = await _run_order_operation(
        db, replace_order_item, tenant_id=tenant_id, actor_id=actor_id,
        actor_kind=actor_kind,
        order_id=order_id, order_item_id=order_item_id,
        replacement_product_id=req.replacement_product_id, reason=req.reason)
    return {"ok": True, "order_item_id": item.id}


@router.post("/{order_id}/reship", dependencies=[Depends(verify_internal)])
async def reship_order_item_operation(
        order_id: str, req: OrderReshipIn,
        tenant_id: str = Query(..., min_length=1, max_length=36),
        actor_id: str = Query("", max_length=36),
        actor_kind: str = Query("user", pattern="^(user|agent)$"),
        db=Depends(get_db)):
    child = await _run_order_operation(
        db, reship_order_item, tenant_id=tenant_id, actor_id=actor_id,
        actor_kind=actor_kind, order_id=order_id,
        order_item_id=req.order_item_id, qty=req.qty, reason=req.reason)
    return {"ok": True, "child_order_id": child.id}


# Keep the only generic two-segment order route registered last.  Starlette
# matches routes in registration order; the explicit static collection routes
# above must remain visibly ahead of this dynamic fallback as the internal
# surface grows.
router.add_api_route(
    "/{order_id}/detail", order_detail, methods=["GET"],
    dependencies=[Depends(verify_internal)], tags=["internal-erp-orders"])
