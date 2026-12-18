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

from datetime import datetime, timedelta, timezone
import hashlib
import json
import logging
import re
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import and_, case, func, or_, select, text
from sqlalchemy.exc import IntegrityError

from MAPstore.core.config import settings
from MAPstore.backend.domain.commerce_order_models import AnalyticsEvent, Order, OrderItem, PaymentRefundReceipt, RefundRequest, ReturnRequest, SellerLedgerEntry, SellerPayout, Shipment, ShipmentItem, ShopCoupon, ShopSession, TrackingEvent, tracking_event_fingerprint
from MAPstore.backend.domain.order_event_models import OrderDomainEvent
from MAPstore.backend.domain.order_models import B2bOrderHandoff, SubscriptionOrderHandoff
from MAPstore.core.database import get_db_for, set_tenant_context
from MAPstore.core.db_bindings import ORDER
from MAPstore.runtime.internal_service_auth import (
    InternalServiceContext, verify_after_sales_internal,
)
from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.services.shop_order import order_statemachine as osm
from MAPstore.services.shop_order.commerce_signal import analytics_environment
from MAPstore.backend.platform_services.shop_settlement import (
    apply_payout_webhook, income_report, request_payout, seller_balance,
    settle_payout,
)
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

_B2B_ALLOWED_CREDIT_TERMS = frozenset({0, 15, 30, 45, 60, 90})

_SENSITIVE_CONFIG_KEYS = frozenset({
    "access_token", "api_key", "authorization", "client_secret",
    "password", "private_key", "secret", "token",
})
_TENANT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,35}$")


def _require_scoped_tenant(value: str) -> str:
    """Reject blank/control-character tenant scopes at the RPC authority."""
    tenant_id = str(value or "").strip()
    if not _TENANT_ID_RE.fullmatch(tenant_id):
        raise HTTPException(422, "tenant_id is required")
    return tenant_id


def _reject_sensitive_config(value: Any, *, path: str = "config") -> None:
    """Do not let an internal caller persist plaintext provider credentials."""
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).strip().lower() in _SENSITIVE_CONFIG_KEYS:
                raise HTTPException(
                    422, f"{path}.{key} is not allowed; use a secret reference")
            _reject_sensitive_config(child, path=f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_sensitive_config(child, path=f"{path}[{index}]")


def _redact_sensitive_config(value: Any) -> Any:
    """Redact legacy rows before returning a DTO across the internal boundary."""
    if isinstance(value, dict):
        return {
            str(key): ("[redacted]" if str(key).strip().lower()
                       in _SENSITIVE_CONFIG_KEYS
                       else _redact_sensitive_config(child))
            for key, child in value.items()
        }
    if isinstance(value, list):
        return [_redact_sensitive_config(child) for child in value]
    return value


def verify_internal(request: Request,
                    x_internal_token: str = Header(default="")) -> None:
    from MAPstore.core.service_credentials import require_commerce_service_request
    require_commerce_service_request(request, x_internal_token)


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


def _order_snapshot(order: Order, items: list[OrderItem] | None = None,
                    shipments: list[dict] | None = None) -> dict:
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
        "brokerage_fee_cents": int(getattr(order, "brokerage_fee_cents", 0) or 0),
        "discount_cents": int(order.discount_cents or 0),
        "tax_cents": int(order.tax_cents or 0),
        "duty_cents": int(order.duty_cents or 0),
        "total_cents": int(order.total_cents or 0),
        "quote_id": getattr(order, "quote_id", "") or "",
        "quote_snapshot": getattr(order, "quote_snapshot", None) or {},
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
        # An explicit empty list is significant to ERP: it distinguishes a
        # paid order that still needs fulfilment from a legacy DTO which did
        # not expose shipment facts at all.
        **({"shipments": shipments} if shipments is not None else {}),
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
        "sale_snapshot": {k: v for k, v in (item.sale_snapshot or {}).items() if k not in {"digital_key", "digital_sha256"}},
        "customization": item.customization or {},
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


async def _shipments_by_order(db, order_ids: list[str]) -> dict[str, list[dict]]:
    """Read shipment DTOs in one ORDER-owned query for a bounded order page.

    Callers pass IDs already selected through ``_tenant_order_filter``.  The
    lookup never accepts arbitrary shipment IDs from ERP, and avoids an N+1
    query that would make the ERP order list incomplete or prohibitively slow
    once a merchant has more than a few orders.
    """
    result = {order_id: [] for order_id in order_ids}
    if not order_ids:
        return result
    rows = (await db.scalars(select(Shipment).where(
        Shipment.order_id.in_(order_ids)).order_by(
            Shipment.shipped_at, Shipment.id))).all()
    for shipment in rows:
        # The set preinitialisation is also a narrow defence if a future query
        # joins shipment records differently: only the selected order IDs are
        # ever returned to the RPC caller.
        if shipment.order_id in result:
            result[shipment.order_id].append(_shipment_snapshot(shipment))
    return result


def _refund_snapshot(row: RefundRequest, *, order_no: str = "") -> dict:
    decided_at = row.reviewed_at if row.status in {
        "approved", "rejected", "cancelled"
    } else None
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
        "decision_reason": row.decision_reason or "",
        "operation_key": row.decision_operation_key or "",
        "order_no": order_no,
        "audit": {
            "decision": row.status if decided_at else "",
            "actor_id": row.reviewed_by or "",
            "decided_at": _iso(decided_at),
            "decision_reason": row.decision_reason or "" if decided_at else "",
            "operation_key": row.decision_operation_key or "" if decided_at else "",
        },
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
    actor_id: str = Field(min_length=1, max_length=36)
    decision_reason: str = Field(..., min_length=1, max_length=1000)
    operation_key: str = Field(default="", max_length=128)
    refund_id: str = Field(default="", max_length=64)

    @field_validator("decision_reason")
    @classmethod
    def validate_decision_reason(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("decision_reason must not be blank")
        return value


class RefundApprovalIn(BaseModel):
    """ERP operator identity for an Order-owned refund execution.

    Approval is deliberately a different RPC from ``decision``.  Changing a
    request to ``approved`` without first receiving a terminal success from
    the payment provider is a money-state lie: the back office would say the
    buyer has been refunded when no funds have moved.
    """

    actor_id: str = Field(min_length=1, max_length=36)
    decision_reason: str = Field(..., min_length=1, max_length=1000)
    operation_key: str = Field(default="", max_length=128)

    @field_validator("decision_reason")
    @classmethod
    def validate_decision_reason(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("decision_reason must not be blank")
        return value


class ReturnDecisionIn(BaseModel):
    actor_id: str = Field(min_length=1, max_length=36)
    decision_reason: str = Field(..., min_length=1, max_length=1000)
    operation_key: str = Field(default="", max_length=128)
    return_address: dict = Field(default_factory=dict)
    note: str = Field(default="", max_length=2000)

    @field_validator("decision_reason")
    @classmethod
    def validate_decision_reason(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("decision_reason must not be blank")
        return value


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
    # Empty keeps the legacy single-currency contract.  The settlement service
    # requires this field whenever more than one currency has an available
    # balance, so callers can never authorize a cross-currency face-value sum.
    currency: str = Field(default="", max_length=8)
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
    rate_bps: int = Field(ge=0, le=10_000)
    de_minimis_cents: int = Field(default=0, ge=0)
    registration_threshold_cents: int = Field(default=0, ge=0)
    reverse_charge: bool = False
    invoice_required: bool = False
    active: bool = True
    notes: str = Field(default="", max_length=255)
    effective_from: str = Field(default="", max_length=64)
    effective_to: str = Field(default="", max_length=64)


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
    idempotency_key: str = Field(default="", max_length=128)


class OrderMergeIn(BaseModel):
    order_ids: list[str] = Field(min_length=2, max_length=500)
    reason: str = Field(default="", max_length=2000)
    idempotency_key: str = Field(default="", max_length=128)


class OrderAddressIn(BaseModel):
    address: dict
    reason: str = Field(default="", max_length=2000)


class OrderReplaceItemIn(BaseModel):
    order_item_id: str = Field(min_length=1, max_length=36)
    replacement_product_id: str = Field(min_length=1, max_length=36)
    replacement_variant_id: str = Field(default="", max_length=36)
    reason: str = Field(default="", max_length=2000)
    idempotency_key: str = Field(default="", max_length=128)


class OrderReshipIn(BaseModel):
    order_item_id: str = Field(min_length=1, max_length=36)
    qty: int = Field(default=1, gt=0)
    reason: str = Field(default="", max_length=2000)
    idempotency_key: str = Field(default="", max_length=128)


class B2bQuoteLineIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=36)
    quote_id: str = Field(min_length=1, max_length=36)
    product_id: str = Field(min_length=1, max_length=36)
    variant_id: str = Field(default="", max_length=36)
    product_name: str = Field(default="", max_length=255)
    variant_sku: str = Field(default="", max_length=64)
    variant_label: str = Field(default="", max_length=255)
    qty: int = Field(gt=0, le=100_000)
    unit_price_cents: int = Field(ge=0)
    line_total_cents: int = Field(ge=0)


class B2bApprovedQuoteIn(BaseModel):
    """Value-only ERP -> Order handoff contract.

    ERP sends immutable quote/contact/line snapshots.  The Order service
    validates their internal consistency and owns the resulting order,
    inventory reservation, and idempotency receipt.
    """
    tenant_id: str = Field(min_length=1, max_length=36)
    quote_id: str = Field(min_length=1, max_length=36)
    contact_id: str = Field(min_length=1, max_length=36)
    quote_status: str = Field(pattern="^approved$")
    quote_snapshot: dict
    contact_snapshot: dict
    lines: list[B2bQuoteLineIn] = Field(min_length=1, max_length=500)
    currency: str = Field(min_length=3, max_length=3)
    subtotal_cents: int = Field(ge=0)
    discount_cents: int = Field(ge=0)
    tax_cents: int = Field(ge=0)
    total_cents: int = Field(ge=0)
    credit_terms_days: int = Field(ge=0, le=365)
    idempotency_key: str = Field(min_length=1, max_length=128)


class SubscriptionInvoiceLineIn(BaseModel):
    product_id: str = Field(min_length=1, max_length=36)
    variant_id: str = Field(default="", max_length=36)
    product_name: str = Field(default="", max_length=255)
    variant_sku: str = Field(default="", max_length=64)
    variant_label: str = Field(default="", max_length=255)
    qty: int = Field(gt=0, le=100_000)
    unit_price_cents: int = Field(ge=0)
    line_total_cents: int = Field(ge=0)


class SubscriptionInvoiceIn(BaseModel):
    """Value-only ERP -> Order authority contract for one billing period."""
    tenant_id: str = Field(min_length=1, max_length=36)
    subscription_id: str = Field(min_length=1, max_length=36)
    billing_period_key: str = Field(min_length=1, max_length=64)
    contact_id: str = Field(min_length=1, max_length=36)
    subscription_snapshot: dict
    contact_snapshot: dict
    product_snapshot: dict
    variant_snapshot: dict = Field(default_factory=dict)
    lines: list[SubscriptionInvoiceLineIn] = Field(min_length=1, max_length=1)
    currency: str = Field(min_length=3, max_length=3)
    subtotal_cents: int = Field(ge=0)
    discount_cents: int = Field(ge=0)
    tax_cents: int = Field(ge=0)
    total_cents: int = Field(ge=0)
    idempotency_key: str = Field(min_length=1, max_length=128)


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
            or_(Order.payment_ref == req.payment_ref,
                Order.waffo_order_id == req.payment_ref),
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


def _b2b_request_hash(req: B2bApprovedQuoteIn) -> str:
    """Fingerprint all handoff facts except no server-side mutable state."""
    encoded = json.dumps(req.model_dump(mode="json"), sort_keys=True,
                         separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _subscription_request_hash(req: SubscriptionInvoiceIn) -> str:
    encoded = json.dumps(req.model_dump(mode="json"), sort_keys=True,
                         separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _b2b_stock_key(handoff: B2bOrderHandoff) -> str:
    """Stable per-attempt key, bounded to Catalog's 128-character contract."""
    raw = (f"b2b:{handoff.tenant_id}:{handoff.idempotency_key}:"
           f"{int(handoff.attempt or 1)}")
    return "b2b-order-stock:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _b2b_order_checkout_key(req: B2bApprovedQuoteIn) -> str:
    """Derive a globally unique Order key from the tenant-scoped request key."""
    raw = f"b2b-order:{req.tenant_id}:{req.idempotency_key}"
    return "b2b-order:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _b2b_order_result(order: Order, *, deduplicated: bool = False) -> dict:
    return {
        "order_id": order.id,
        "order_no": order.order_no,
        "status": order.status,
        "payment_provider": order.payment_provider or "invoice",
        "payment_status": "invoice_pending",
        "currency": order.currency,
        "subtotal_cents": int(order.subtotal_cents or 0),
        "discount_cents": int(order.discount_cents or 0),
        "tax_cents": int(order.tax_cents or 0),
        "total_cents": int(order.total_cents or 0),
        "deduplicated": deduplicated,
    }


def _assert_unpaid_invoice_order(order: Order, *, kind: str) -> None:
    """Reject a receipt that points at a paid/non-invoice Order.

    Handoff receipts are not allowed to launder a later payment-state change
    into a billing success response.  A mismatch is an integrity incident and
    must be reconciled by the owning Order service.
    """
    if order.status != "pending_payment" or order.payment_provider != "invoice":
        raise HTTPException(503, f"{kind} receipt points to an invalid Order")


async def _b2b_compensate_stock(tenant_id: str, lines: list[dict],
                                stock_key: str) -> None:
    """Release a reservation through Catalog, failing closed if it cannot."""
    result = await catalog_client.adjust_stock(
        lines, tenant_id=tenant_id, release=True,
        idempotency_key=f"{stock_key}:release")
    if not result.get("ok"):
        raise HTTPException(503, "inventory compensation was not acknowledged")


async def _b2b_fail_after_stock(db, handoff_id: str, tenant_id: str,
                                lines: list[dict], stock_key: str,
                                error: str) -> None:
    """Persist compensation intent, release stock, then mark the attempt failed.

    Any failure after Catalog accepts a reservation must compensate before the
    request is retried.  ``compensating`` is committed before the RPC, so a
    crash can safely replay the same release key.
    """
    await _b2b_mark_compensating(db, handoff_id, lines, error)
    try:
        await _b2b_compensate_stock(tenant_id, lines, stock_key)
    except HTTPException:
        # Keep the durable state compensating.  A later same-key request must
        # replay release before starting a new reservation attempt.
        raise
    except Exception as exc:
        raise HTTPException(503, "inventory compensation requires reconciliation") from exc
    await _b2b_mark_failed(db, handoff_id, error)


async def _b2b_mark_compensating(db, handoff_id: str, lines: list[dict],
                                 error: str) -> None:
    """Durably record that a Catalog release is required before retry."""
    row = await db.scalar(select(B2bOrderHandoff).where(
        B2bOrderHandoff.id == handoff_id).with_for_update())
    if row is not None:
        row.status = "compensating"
        row.stock_lines = list(lines)
        row.last_error = str(error or "")[:2000]
        await db.commit()


async def _b2b_mark_failed(db, handoff_id: str, error: str,
                           *, manual_review: bool = False) -> None:
    row = await db.scalar(select(B2bOrderHandoff).where(
        B2bOrderHandoff.id == handoff_id).with_for_update())
    if row is not None:
        row.status = "manual_review" if manual_review else "failed"
        row.last_error = str(error or "")[:2000]
        await db.commit()


async def _b2b_replay_compensation(db, handoff: B2bOrderHandoff) -> None:
    """Finish a previously recorded release before another reserve attempt."""
    lines = list(handoff.stock_lines or [])
    if lines:
        await _b2b_compensate_stock(
            handoff.tenant_id, lines, _b2b_stock_key(handoff))
    await _b2b_mark_failed(db, handoff.id, handoff.last_error)
    # ``_b2b_mark_failed`` uses a locking read and its own commit.  Keep the
    # caller's instance in sync so the retry branch below increments the new
    # attempt instead of treating this stale row as compensating.
    handoff.status = "failed"


def _subscription_order_checkout_key(tenant_id: str, subscription_id: str,
                                     period_key: str) -> str:
    raw = f"subscription-invoice:{tenant_id}:{subscription_id}:{period_key}"
    return "subscription-invoice:" + hashlib.sha256(
        raw.encode("utf-8")).hexdigest()


def _subscription_stock_key(handoff: SubscriptionOrderHandoff) -> str:
    raw = (f"subscription:{handoff.tenant_id}:{handoff.subscription_id}:"
           f"{handoff.billing_period_key}:{int(handoff.attempt or 1)}")
    return "subscription-order-stock:" + hashlib.sha256(
        raw.encode("utf-8")).hexdigest()


def _subscription_order_result(order: Order, *, deduplicated: bool = False) -> dict:
    return {
        "order_id": order.id,
        "order_no": order.order_no,
        "status": order.status,
        "payment_provider": order.payment_provider or "invoice",
        "payment_status": "invoice_pending",
        "currency": order.currency,
        "subtotal_cents": int(order.subtotal_cents or 0),
        "discount_cents": int(order.discount_cents or 0),
        "tax_cents": int(order.tax_cents or 0),
        "total_cents": int(order.total_cents or 0),
        "deduplicated": deduplicated,
    }


async def _subscription_compensate_stock(tenant_id: str, lines: list[dict],
                                         stock_key: str) -> None:
    result = await catalog_client.adjust_stock(
        lines, tenant_id=tenant_id, release=True,
        idempotency_key=f"{stock_key}:release")
    if not result.get("ok"):
        raise HTTPException(503, "subscription inventory compensation was not acknowledged")


async def _subscription_mark_failed(db, handoff_id: str, error: str,
                                    *, manual_review: bool = False) -> None:
    row = await db.scalar(select(SubscriptionOrderHandoff).where(
        SubscriptionOrderHandoff.id == handoff_id).with_for_update())
    if row is not None:
        row.status = "manual_review" if manual_review else "failed"
        row.last_error = str(error or "")[:2000]
        await db.commit()


async def _subscription_mark_compensating(db, handoff_id: str,
                                          lines: list[dict], error: str) -> None:
    row = await db.scalar(select(SubscriptionOrderHandoff).where(
        SubscriptionOrderHandoff.id == handoff_id).with_for_update())
    if row is not None:
        row.status = "compensating"
        row.stock_lines = list(lines)
        row.last_error = str(error or "")[:2000]
        await db.commit()


async def _subscription_fail_after_stock(
        db, handoff_id: str, tenant_id: str, lines: list[dict], stock_key: str,
        error: str) -> None:
    await _subscription_mark_compensating(db, handoff_id, lines, error)
    try:
        await _subscription_compensate_stock(tenant_id, lines, stock_key)
    except HTTPException:
        # Keep compensating so a later retry replays the same release key.
        raise
    except Exception as exc:
        raise HTTPException(
            503, "subscription inventory compensation requires reconciliation") from exc
    await _subscription_mark_failed(db, handoff_id, error)


async def _subscription_replay_compensation(
        db, handoff: SubscriptionOrderHandoff) -> None:
    lines = list(handoff.stock_lines or [])
    if lines:
        await _subscription_compensate_stock(
            handoff.tenant_id, lines, _subscription_stock_key(handoff))
    await _subscription_mark_failed(db, handoff.id, handoff.last_error)
    handoff.status = "failed"


@router.post("/b2b/approved-quote", dependencies=[Depends(verify_internal)])
async def create_b2b_order_from_quote(req: B2bApprovedQuoteIn,
                                      db=Depends(get_db)):
    """Order authority for an approved B2B quote.

    This endpoint deliberately does not use the public checkout/payment path:
    it creates an explicitly unpaid invoice order and reserves stock through
    Catalog's conditional, idempotent RPC.  Price and contact facts are the
    approved snapshots supplied by ERP, never re-read from a mutable ERP or
    catalog table.
    """
    currency = (req.currency or "").strip().upper()
    if len(currency) != 3 or not currency.isalpha():
        raise HTTPException(422, "currency must be a three-letter ISO code")
    if req.quote_snapshot.get("quote_id") != req.quote_id:
        raise HTTPException(409, "quote snapshot is not bound to quote_id")
    if req.quote_snapshot.get("tenant_id") != req.tenant_id:
        raise HTTPException(409, "quote snapshot tenant mismatch")
    if req.quote_snapshot.get("contact_id") != req.contact_id:
        raise HTTPException(409, "quote snapshot contact mismatch")
    if req.quote_snapshot.get("status") != "approved":
        raise HTTPException(409, "quote snapshot is not approved")
    if not req.quote_snapshot.get("approved_at"):
        raise HTTPException(409, "quote snapshot is missing approved_at")
    try:
        approved_at = datetime.fromisoformat(
            str(req.quote_snapshot["approved_at"]).replace("Z", "+00:00"))
    except (TypeError, ValueError) as exc:
        raise HTTPException(409, "quote approval snapshot is invalid") from exc
    if approved_at.tzinfo is not None:
        approved_at = approved_at.astimezone(timezone.utc).replace(tzinfo=None)
    if approved_at > datetime.utcnow():
        raise HTTPException(409, "quote approval snapshot is in the future")
    if req.contact_snapshot.get("tenant_id") != req.tenant_id:
        raise HTTPException(409, "contact snapshot tenant mismatch")
    if req.contact_snapshot.get("contact_id") != req.contact_id:
        raise HTTPException(409, "contact snapshot contact mismatch")
    if not req.contact_snapshot.get("profile_id"):
        raise HTTPException(409, "contact snapshot is missing profile identity")
    if req.credit_terms_days not in _B2B_ALLOWED_CREDIT_TERMS:
        raise HTTPException(409, "credit terms are not an approved B2B term")

    expires_at = req.quote_snapshot.get("expires_at")
    if expires_at:
        try:
            expires = datetime.fromisoformat(str(expires_at).replace("Z", "+00:00"))
            if expires.tzinfo is not None:
                expires = expires.astimezone(timezone.utc).replace(tzinfo=None)
        except ValueError as exc:
            raise HTTPException(409, "quote expiration snapshot is invalid") from exc
        if expires <= datetime.utcnow():
            raise HTTPException(409, "quote has expired")

    subtotal = 0
    stock_lines: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for line in req.lines:
        if line.tenant_id != req.tenant_id or line.quote_id != req.quote_id:
            raise HTTPException(409, "quote line is not bound to quote tenant/id")
        if line.line_total_cents != line.qty * line.unit_price_cents:
            raise HTTPException(409, "quote line amount is invalid")
        identity = (line.product_id, line.variant_id or "")
        if identity in seen:
            raise HTTPException(409, "quote contains duplicate product/variant lines")
        seen.add(identity)
        subtotal += line.line_total_cents
        stock_lines.append({"product_id": line.product_id,
                            "variant_id": line.variant_id or "",
                            "qty": line.qty})
    if subtotal != req.subtotal_cents:
        raise HTTPException(409, "quote subtotal does not match its lines")
    if req.discount_cents > subtotal:
        raise HTTPException(409, "quote discount exceeds subtotal")
    if req.total_cents != subtotal - req.discount_cents + req.tax_cents:
        raise HTTPException(409, "quote total does not match its lines")
    snapshot_currency = str(req.quote_snapshot.get("currency") or "").strip().upper()
    if snapshot_currency != currency:
        raise HTTPException(409, "quote snapshot currency mismatch")
    for name in ("subtotal_cents", "discount_cents", "tax_cents", "total_cents",
                 "credit_terms_days"):
        try:
            snapshot_value = int(req.quote_snapshot.get(name, -1))
        except (TypeError, ValueError) as exc:
            raise HTTPException(409, f"quote snapshot {name} is invalid") from exc
        if snapshot_value != int(getattr(req, name)):
            raise HTTPException(409, f"quote snapshot {name} mismatch")

    request_hash = _b2b_request_hash(req)
    checkout_key = _b2b_order_checkout_key(req)
    handoff = await db.scalar(select(B2bOrderHandoff).where(
        B2bOrderHandoff.tenant_id == req.tenant_id,
        B2bOrderHandoff.idempotency_key == req.idempotency_key).with_for_update())
    if handoff is None:
        handoff = B2bOrderHandoff(
            tenant_id=req.tenant_id, idempotency_key=req.idempotency_key,
            request_hash=request_hash, quote_id=req.quote_id,
            contact_id=req.contact_id, stock_lines=stock_lines,
            status="reserving", attempt=1)
        db.add(handoff)
        try:
            await db.flush()
            await db.commit()
        except IntegrityError:
            await db.rollback()
            handoff = await db.scalar(select(B2bOrderHandoff).where(
                B2bOrderHandoff.tenant_id == req.tenant_id,
                B2bOrderHandoff.idempotency_key == req.idempotency_key).with_for_update())
            if handoff is None:
                raise HTTPException(409, "B2B handoff claim is in progress")
    if handoff.request_hash != request_hash:
        raise HTTPException(409, "idempotency key was already used for another B2B quote")
    if handoff.status == "manual_review":
        raise HTTPException(503, "B2B handoff requires inventory reconciliation")
    if handoff.status == "compensating":
        # The previous worker committed intent before attempting release.  Do
        # not reserve again until the same release operation is acknowledged.
        try:
            await _b2b_replay_compensation(db, handoff)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(
                503, "inventory compensation requires reconciliation") from exc
    if handoff.status == "completed" and handoff.order_id:
        order = await db.scalar(select(Order).where(
            Order.id == handoff.order_id,
            Order.tenant_id == req.tenant_id,
            Order.seller_tenant_id == req.tenant_id).with_for_update())
        if order is not None:
            _assert_unpaid_invoice_order(order, kind="B2B handoff")
            return _b2b_order_result(order, deduplicated=True)
        # A completed receipt without its Order is an integrity incident, not
        # permission to create a second order.
        raise HTTPException(503, "B2B handoff receipt has no Order")

    # A crashed worker may leave creating + order_id after Order committed but
    # before the completion checkpoint.  Recover it idempotently.
    if handoff.order_id:
        order = await db.scalar(select(Order).where(
            Order.id == handoff.order_id,
            Order.tenant_id == req.tenant_id,
            Order.seller_tenant_id == req.tenant_id).with_for_update())
        if order is not None:
            _assert_unpaid_invoice_order(order, kind="B2B handoff")
            handoff.status = "completed"
            await db.commit()
            return _b2b_order_result(order, deduplicated=True)
        handoff.order_id = ""
        handoff.status = "reserving"
        await db.commit()

    if handoff.status == "failed":
        handoff.attempt = int(handoff.attempt or 1) + 1
        handoff.status = "reserving"
        handoff.last_error = ""
        handoff.stock_lines = stock_lines
        await db.commit()
    elif handoff.status not in {"reserving", "creating"}:
        raise HTTPException(409, "B2B handoff is not retryable")

    stock_key = _b2b_stock_key(handoff)
    try:
        result = await catalog_client.adjust_stock(
            stock_lines, tenant_id=req.tenant_id, release=False,
            idempotency_key=stock_key)
    except Exception:
        # Keep reserving state: the same idempotent stock key is safe to retry.
        raise
    if not result.get("ok"):
        await _b2b_mark_failed(db, handoff.id, "inventory unavailable")
        raise HTTPException(409, "inventory unavailable")

    order = Order(
        tenant_id=req.tenant_id, seller_tenant_id=req.tenant_id,
        user_id=str(req.contact_snapshot.get("user_id") or ""),
        guest_email=str(req.contact_snapshot.get("email") or ""),
        order_no="B2B-" + hashlib.sha256(
            f"{req.tenant_id}:{req.idempotency_key}".encode()).hexdigest()[:20].upper(),
        status="pending_payment", payment_provider="invoice",
        currency=currency, subtotal_cents=req.subtotal_cents,
        discount_cents=req.discount_cents, tax_cents=req.tax_cents,
        total_cents=req.total_cents, address={},
        checkout_idempotency_key=checkout_key,
        checkout_request_hash=request_hash,
        b2b_quote_id=req.quote_id, b2b_contact_id=req.contact_id,
        b2b_quote_snapshot=req.quote_snapshot,
        b2b_contact_snapshot=req.contact_snapshot,
        b2b_handoff_request_hash=request_hash,
    )
    db.add(order)
    handoff.status = "creating"
    handoff.order_id = order.id or ""
    handoff_id = handoff.id
    attempted_order_id = ""
    # ``uid`` is a SQLAlchemy default and is assigned only at INSERT.  Flush
    # first so the durable handoff row carries the actual order id atomically.
    try:
        await db.flush()
        handoff.order_id = order.id
        attempted_order_id = order.id
        for line in req.lines:
            db.add(OrderItem(
                tenant_id=req.tenant_id, order_id=order.id,
                product_id=line.product_id, product_name=line.product_name,
                unit_price_cents=line.unit_price_cents, qty=line.qty,
                variant_id=line.variant_id or "", variant_sku=line.variant_sku,
                variant_label=line.variant_label,
            ))
        db.add(OrderDomainEvent(
            tenant_id=req.tenant_id, event_type="order.created",
            idempotency_key=f"{checkout_key}:created",
            aggregate_type="order", aggregate_id=order.id,
            payload={"order_id": order.id, "order_no": order.order_no,
                     "status": order.status, "total_cents": order.total_cents,
                     "kind": "b2b_invoice"},
        ))
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = await db.scalar(select(Order).where(
            Order.checkout_idempotency_key == checkout_key,
            Order.tenant_id == req.tenant_id,
            Order.seller_tenant_id == req.tenant_id))
        if existing is not None:
            _assert_unpaid_invoice_order(existing, kind="B2B handoff")
            if existing.checkout_request_hash != request_hash:
                await _b2b_fail_after_stock(
                    db, handoff.id, req.tenant_id, stock_lines, stock_key,
                    "idempotency key was already used for another order")
                raise HTTPException(409, "idempotency key was already used for another order")
            handoff = await db.scalar(select(B2bOrderHandoff).where(
                B2bOrderHandoff.id == handoff.id).with_for_update())
            handoff.order_id = existing.id
            handoff.status = "completed"
            await db.commit()
            return _b2b_order_result(existing, deduplicated=True)
        await _b2b_fail_after_stock(
            db, handoff.id, req.tenant_id, stock_lines, stock_key,
            "Order creation failed")
        raise HTTPException(503, "Order creation failed; inventory was compensated")
    except Exception as exc:
        await db.rollback()
        # A commit error is ambiguous: the database may have committed the
        # Order before the connection failed.  Resolve by id before releasing
        # stock, otherwise a successfully committed Order could lose its
        # reservation and a retry would incorrectly treat it as new.
        committed_order = await db.scalar(select(Order).where(
            Order.id == attempted_order_id,
            Order.tenant_id == req.tenant_id,
            Order.seller_tenant_id == req.tenant_id))
        if committed_order is not None:
            _assert_unpaid_invoice_order(committed_order, kind="B2B handoff")
            handoff = await db.scalar(select(B2bOrderHandoff).where(
                B2bOrderHandoff.id == handoff_id).with_for_update())
            if handoff is not None:
                handoff.order_id = committed_order.id
                handoff.status = "completed"
                await db.commit()
            return _b2b_order_result(committed_order, deduplicated=True)
        await _b2b_fail_after_stock(
            db, handoff_id, req.tenant_id, stock_lines, stock_key, str(exc))
        raise HTTPException(503, "Order creation failed; inventory was compensated") from exc

    # This checkpoint is intentionally separate from the Order commit.  If it
    # fails, the next same-key request observes order_id and completes it;
    # no second Order or stock reservation can be produced.
    try:
        handoff.status = "completed"
        await db.commit()
    except Exception:
        await db.rollback()
    return _b2b_order_result(order)


@router.post("/subscriptions/invoice", dependencies=[Depends(verify_internal)])
async def create_subscription_invoice(req: SubscriptionInvoiceIn,
                                      db=Depends(get_db)):
    """Create one unpaid invoice Order for one subscription billing period."""
    expected_key = _subscription_order_checkout_key(
        req.tenant_id, req.subscription_id, req.billing_period_key)
    if req.idempotency_key != expected_key:
        raise HTTPException(409, "subscription invoice key is not period-scoped")
    snapshot = req.subscription_snapshot
    if (snapshot.get("subscription_id") != req.subscription_id
            or snapshot.get("tenant_id") != req.tenant_id
            or snapshot.get("billing_period_key") != req.billing_period_key
            or snapshot.get("status") != "active"):
        raise HTTPException(409, "subscription snapshot is not bound")
    if snapshot.get("product_id") != req.lines[0].product_id:
        raise HTTPException(409, "subscription product snapshot mismatch")
    if snapshot.get("variant_id", "") != (req.lines[0].variant_id or ""):
        raise HTTPException(409, "subscription variant snapshot mismatch")
    if req.contact_snapshot.get("tenant_id") != req.tenant_id:
        raise HTTPException(409, "subscription contact tenant mismatch")
    if req.contact_snapshot.get("contact_id") != req.contact_id:
        raise HTTPException(409, "subscription contact mismatch")
    if not req.contact_snapshot.get("profile_id"):
        raise HTTPException(409, "subscription contact profile is missing")
    if (not isinstance(req.product_snapshot.get("id"), str)
            or req.product_snapshot.get("id") != req.lines[0].product_id
            or not isinstance(req.product_snapshot.get("tenant_id"), str)
            or req.product_snapshot.get("tenant_id") != req.tenant_id
            or req.product_snapshot.get("active") is not True
            or not isinstance(req.product_snapshot.get("name"), str)
            or not req.product_snapshot["name"].strip()):
        raise HTTPException(409, "subscription product snapshot is invalid")
    line = req.lines[0]
    if line.line_total_cents != line.qty * line.unit_price_cents:
        raise HTTPException(409, "subscription invoice line amount is invalid")
    try:
        snapshot_qty = int(snapshot.get("quantity", -1))
        product_price = req.product_snapshot.get("price_cents", -1)
        variant_unit_price = req.variant_snapshot.get(
            "unit_price_cents", product_price)
    except (TypeError, ValueError) as exc:
        raise HTTPException(409, "subscription price snapshot is invalid") from exc
    if (isinstance(product_price, bool) or not isinstance(product_price, int)
            or product_price < 0):
        raise HTTPException(409, "subscription product price snapshot is invalid")
    if (isinstance(variant_unit_price, bool)
            or not isinstance(variant_unit_price, int)
            or variant_unit_price < 0):
        raise HTTPException(409, "subscription variant price snapshot is invalid")
    if snapshot_qty != line.qty or line.unit_price_cents != variant_unit_price:
        raise HTTPException(409, "subscription quantity/price snapshot mismatch")
    if req.variant_snapshot:
        if (not isinstance(req.variant_snapshot.get("id"), str)
                or req.variant_snapshot.get("id") != line.variant_id
                or req.variant_snapshot.get("product_id") != line.product_id
                or req.variant_snapshot.get("tenant_id") != req.tenant_id
                or req.variant_snapshot.get("active") is not True
                or not isinstance(req.variant_snapshot.get("sku"), str)
                or not req.variant_snapshot["sku"].strip()
                or not isinstance(req.variant_snapshot.get("price_cents"), int)
                or req.variant_snapshot["price_cents"] < 0
                or not isinstance(req.variant_snapshot.get("unit_price_cents"), int)
                or req.variant_snapshot["unit_price_cents"] < 0):
            raise HTTPException(409, "subscription variant snapshot is invalid")
    currency = str(req.currency or "").strip().upper()
    if len(currency) != 3 or not currency.isalpha():
        raise HTTPException(409, "subscription invoice currency is invalid")
    if str(req.product_snapshot.get("currency") or "").strip().upper() != currency:
        raise HTTPException(409, "subscription product currency mismatch")
    if req.discount_cents != 0 or req.tax_cents != 0:
        raise HTTPException(409, "subscription invoice cannot add discount or tax")
    if req.subtotal_cents != line.line_total_cents or req.total_cents != req.subtotal_cents:
        raise HTTPException(409, "subscription invoice total is invalid")

    request_hash = _subscription_request_hash(req)
    stock_lines = [{"product_id": line.product_id,
                    "variant_id": line.variant_id or "", "qty": line.qty}]
    handoff = await db.scalar(select(SubscriptionOrderHandoff).where(
        SubscriptionOrderHandoff.tenant_id == req.tenant_id,
        SubscriptionOrderHandoff.idempotency_key == req.idempotency_key
    ).with_for_update())
    if handoff is None:
        handoff = SubscriptionOrderHandoff(
            tenant_id=req.tenant_id, subscription_id=req.subscription_id,
            billing_period_key=req.billing_period_key,
            idempotency_key=req.idempotency_key, request_hash=request_hash,
            stock_lines=stock_lines, status="reserving", attempt=1)
        db.add(handoff)
        try:
            await db.flush()
            await db.commit()
        except IntegrityError:
            await db.rollback()
            handoff = await db.scalar(select(SubscriptionOrderHandoff).where(
                SubscriptionOrderHandoff.tenant_id == req.tenant_id,
                SubscriptionOrderHandoff.idempotency_key == req.idempotency_key
            ).with_for_update())
            if handoff is None:
                raise HTTPException(409, "subscription invoice claim is in progress")
    if handoff.request_hash != request_hash:
        raise HTTPException(409, "subscription invoice key payload mismatch")
    if handoff.status == "manual_review":
        raise HTTPException(503, "subscription invoice requires reconciliation")
    if handoff.status == "compensating":
        try:
            await _subscription_replay_compensation(db, handoff)
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(503, "subscription inventory compensation requires reconciliation") from exc
    if handoff.status == "completed" and handoff.order_id:
        order = await db.scalar(select(Order).where(
            Order.id == handoff.order_id,
            Order.tenant_id == req.tenant_id,
            Order.seller_tenant_id == req.tenant_id,
            Order.subscription_id == req.subscription_id,
            Order.subscription_billing_period == req.billing_period_key))
        if order is None:
            raise HTTPException(503, "subscription invoice receipt has no scoped Order")
        _assert_unpaid_invoice_order(order, kind="subscription billing")
        return _subscription_order_result(order, deduplicated=True)
    if handoff.order_id:
        order = await db.scalar(select(Order).where(
            Order.id == handoff.order_id,
            Order.tenant_id == req.tenant_id,
            Order.seller_tenant_id == req.tenant_id,
            Order.subscription_id == req.subscription_id,
            Order.subscription_billing_period == req.billing_period_key))
        if order is not None:
            _assert_unpaid_invoice_order(order, kind="subscription billing")
            handoff.status = "completed"
            await db.commit()
            return _subscription_order_result(order, deduplicated=True)
        handoff.order_id = ""
        handoff.status = "reserving"
        await db.commit()
    if handoff.status == "failed":
        handoff.attempt = int(handoff.attempt or 1) + 1
        handoff.status = "reserving"
        handoff.last_error = ""
        handoff.stock_lines = stock_lines
        await db.commit()
    elif handoff.status not in {"reserving", "creating"}:
        raise HTTPException(409, "subscription invoice is not retryable")

    stock_key = _subscription_stock_key(handoff)
    try:
        result = await catalog_client.adjust_stock(
            stock_lines, tenant_id=req.tenant_id, release=False,
            idempotency_key=stock_key)
    except Exception:
        raise
    if not result.get("ok"):
        await _subscription_mark_failed(db, handoff.id, "inventory unavailable")
        raise HTTPException(409, "subscription inventory unavailable")

    order = Order(
        tenant_id=req.tenant_id, seller_tenant_id=req.tenant_id,
        user_id=str(req.contact_snapshot.get("user_id") or ""),
        guest_email=str(req.contact_snapshot.get("email") or ""),
        order_no="SUB-" + hashlib.sha256(
            f"{req.tenant_id}:{req.subscription_id}:{req.billing_period_key}".encode()
        ).hexdigest()[:20].upper(),
        status="pending_payment", payment_provider="invoice", currency=currency,
        subtotal_cents=req.subtotal_cents, discount_cents=0, tax_cents=0,
        total_cents=req.total_cents, address={},
        checkout_idempotency_key=req.idempotency_key,
        checkout_request_hash=request_hash,
        subscription_id=req.subscription_id,
        subscription_billing_period=req.billing_period_key,
        subscription_invoice_request_hash=request_hash,
    )
    db.add(order)
    handoff.status = "creating"
    handoff.order_id = order.id or ""
    handoff_id = handoff.id
    attempted_order_id = ""
    try:
        await db.flush()
        handoff.order_id = order.id
        attempted_order_id = order.id
        db.add(OrderItem(
            tenant_id=req.tenant_id, order_id=order.id,
            product_id=line.product_id, product_name=line.product_name,
            unit_price_cents=line.unit_price_cents, qty=line.qty,
            variant_id=line.variant_id or "", variant_sku=line.variant_sku,
            variant_label=line.variant_label,
        ))
        db.add(OrderDomainEvent(
            tenant_id=req.tenant_id, event_type="order.created",
            idempotency_key=f"{req.idempotency_key}:created",
            aggregate_type="order", aggregate_id=order.id,
            payload={"order_id": order.id, "order_no": order.order_no,
                     "status": order.status, "total_cents": order.total_cents,
                     "kind": "subscription_invoice"},
        ))
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = await db.scalar(select(Order).where(
            Order.checkout_idempotency_key == req.idempotency_key,
            Order.tenant_id == req.tenant_id,
            Order.seller_tenant_id == req.tenant_id))
        if existing is None:
            existing = await db.scalar(select(Order).where(
                Order.tenant_id == req.tenant_id,
                Order.seller_tenant_id == req.tenant_id,
                Order.subscription_id == req.subscription_id,
                Order.subscription_billing_period == req.billing_period_key))
        if existing is not None:
            _assert_unpaid_invoice_order(existing, kind="subscription billing")
            if existing.subscription_invoice_request_hash != request_hash:
                await _subscription_fail_after_stock(
                    db, handoff.id, req.tenant_id, stock_lines, stock_key,
                    "subscription invoice payload conflict")
                raise HTTPException(409, "subscription invoice period already has another Order")
            handoff = await db.scalar(select(SubscriptionOrderHandoff).where(
                SubscriptionOrderHandoff.id == handoff.id).with_for_update())
            handoff.order_id = existing.id
            handoff.status = "completed"
            await db.commit()
            return _subscription_order_result(existing, deduplicated=True)
        await _subscription_fail_after_stock(
            db, handoff.id, req.tenant_id, stock_lines, stock_key,
            "subscription Order creation failed")
        raise HTTPException(503, "subscription Order creation failed; inventory was compensated")
    except Exception as exc:
        await db.rollback()
        committed_order = await db.scalar(select(Order).where(
            Order.id == attempted_order_id,
            Order.tenant_id == req.tenant_id,
            Order.seller_tenant_id == req.tenant_id,
            Order.subscription_id == req.subscription_id,
            Order.subscription_billing_period == req.billing_period_key))
        if committed_order is not None:
            _assert_unpaid_invoice_order(committed_order, kind="subscription billing")
            handoff = await db.scalar(select(SubscriptionOrderHandoff).where(
                SubscriptionOrderHandoff.id == handoff_id).with_for_update())
            if handoff is not None:
                handoff.order_id = committed_order.id
                handoff.status = "completed"
                await db.commit()
            return _subscription_order_result(committed_order, deduplicated=True)
        await _subscription_fail_after_stock(
            db, handoff_id, req.tenant_id, stock_lines, stock_key, str(exc))
        raise HTTPException(503, "subscription Order creation failed; inventory was compensated") from exc

    try:
        handoff.status = "completed"
        await db.commit()
    except Exception:
        await db.rollback()
    return _subscription_order_result(order)


@router.get("/tenant-orders", dependencies=[Depends(verify_internal)])
async def tenant_orders(
        tenant_id: str = Query(..., min_length=1, max_length=36),
        since: str = "", until: str = "", status: str = "",
        limit: int = Query(50, ge=1, le=500),
        offset: int = Query(0, ge=0, le=1_000_000),
        db=Depends(get_db)):
    """ERP 的订单增量列表；订单域只返回 seller tenant 所属订单。"""
    stmt = select(Order).where(_tenant_order_filter(tenant_id))
    if since:
        stmt = stmt.where(Order.updated_at >= _parse_time(since, "since"))
    if until:
        stmt = stmt.where(Order.updated_at < _parse_time(until, "until"))
    if status:
        stmt = stmt.where(Order.status == status)
    total = int(await db.scalar(
        select(func.count()).select_from(stmt.subquery())) or 0)
    rows = (await db.scalars(stmt.order_by(Order.updated_at.desc(), Order.id)
                             .offset(offset).limit(limit))).all()
    shipments = await _shipments_by_order(db, [row.id for row in rows])
    return {"orders": [_order_snapshot(
        row, shipments=shipments.get(row.id, [])) for row in rows],
            "offset": offset, "limit": limit, "total": total,
            "has_more": offset + len(rows) < total}


async def order_detail(order_id: str,
                       tenant_id: str = Query(..., min_length=1, max_length=36),
                       db=Depends(get_db)):
    order = await _load_order(db, tenant_id, order_id)
    items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id, OrderItem.tenant_id == order.tenant_id)
        .order_by(OrderItem.id))).all()
    shipments = await _shipments_by_order(db, [order.id])
    result = _order_snapshot(order, list(items), shipments.get(order.id, []))
    if any((item.sale_snapshot or {}).get("kind") == "subscription" for item in items):
        from MAPstore.backend.domain.commerce_order_models import ShopSubscription, ShopSubscriptionInvoice
        from MAPstore.services.shop_order.subscriptions import subscription_public
        sub = await db.scalar(select(ShopSubscription).where(ShopSubscription.order_id == order.id))
        if sub:
            invoices = (await db.scalars(select(ShopSubscriptionInvoice).where(
                ShopSubscriptionInvoice.order_id == order.id).order_by(ShopSubscriptionInvoice.created_at.desc()).limit(50))).all()
            result['subscription'] = {**subscription_public(sub), 'updated_at': _iso(sub.updated_at),
                'invoices': [{'id': i.id, 'amount_paid': i.amount_paid, 'refunded_cents': i.refunded_cents,
                    'currency': i.currency, 'status': i.status} for i in invoices]}
    return result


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


async def merchant_transaction_facts(
        db, tenant_id: str, start: datetime, end: datetime,
        market: str = "") -> dict:
    """Aggregate money only from provider-verified Order-owned facts.

    ``paid_at`` is accepted only with a non-empty provider payment reference
    and a paid order state. Refund receipts are accepted only after the
    provider verifier has written a succeeded receipt. The receipt table's
    provider/idempotency/order-position constraints make a replay one durable
    receipt, so a callback retry cannot multiply the sum.
    """
    owned = _tenant_order_filter(tenant_id)
    production = Order.is_test.is_(False)
    market_where = []
    if market:
        market_where.append(
            func.upper(Order.address["country"].as_string()) == market)

    paid_where = [
        owned, production, Order.status.in_(osm.PAID_STATUSES),
        Order.paid_at.is_not(None), Order.payment_ref != "",
        Order.paid_at >= start, Order.paid_at < end, *market_where,
    ]
    paid_rows = (await db.execute(
        select(Order.currency, func.count(Order.id),
               func.coalesce(func.sum(Order.total_cents), 0))
        .where(*paid_where).group_by(Order.currency)
        .order_by(Order.currency))).all()
    gmv_by_currency = [
        {"currency": str(currency or "UNKNOWN"), "count": int(count or 0),
         "amount_cents": int(amount or 0)}
        for currency, count, amount in paid_rows]

    refund_rows = (await db.execute(
        select(PaymentRefundReceipt.currency,
               func.count(PaymentRefundReceipt.id),
               func.coalesce(func.sum(PaymentRefundReceipt.amount_cents), 0))
        .join(Order, Order.id == PaymentRefundReceipt.order_id)
        .where(owned, production, *market_where,
               PaymentRefundReceipt.status == "succeeded",
               PaymentRefundReceipt.provider_verified_at.is_not(None),
               PaymentRefundReceipt.provider_verified_at >= start,
               PaymentRefundReceipt.provider_verified_at < end)
        .group_by(PaymentRefundReceipt.currency)
        .order_by(PaymentRefundReceipt.currency))).all()
    refunds_by_currency = [
        {"currency": str(currency or "UNKNOWN"), "count": int(count or 0),
         "amount_cents": int(amount or 0)}
        for currency, count, amount in refund_rows]

    money = {}
    for row in gmv_by_currency:
        money.setdefault(row["currency"], {})["gmv"] = row["amount_cents"]
    for row in refunds_by_currency:
        money.setdefault(row["currency"], {})["refund"] = row["amount_cents"]
    net_by_currency = [
        {"currency": currency, "count": 0,
         "amount_cents": values.get("gmv", 0) - values.get("refund", 0)}
        for currency, values in sorted(money.items())]
    return {
        "paid_count": sum(row["count"] for row in gmv_by_currency),
        "gmv_by_currency": gmv_by_currency,
        "refunds_by_currency": refunds_by_currency,
        "net_by_currency": net_by_currency,
        "paid_where": paid_where,
    }


@router.get("/analytics/merchant-funnel", dependencies=[Depends(verify_internal)])
async def merchant_funnel(
        tenant_id: str = Query(..., min_length=1, max_length=36),
        days: int = Query(7, ge=1, le=90), market: str = Query("", max_length=2),
        since: str = Query("", max_length=64), until: str = Query("", max_length=64),
        db=Depends(get_db)):
    """Return the merchant-safe portion of the storefront conversion funnel.

    Only v2 browser events with a Catalog/Platform verified seller identity
    participate. They are physically platform-tenant rows for consent and RLS,
    so this internal-only RPC binds that platform tenant before exact seller
    filtering. Money remains sourced only from Order and refund receipts.
    """
    tenant_id = _require_scoped_tenant(tenant_id)
    market = str(market or "").strip().upper()
    if market and not re.fullmatch(r"[A-Z]{2}", market):
        raise HTTPException(422, "market must be an ISO 3166-1 alpha-2 code")
    end = _parse_time(until, "until") if until else datetime.now(timezone.utc).replace(tzinfo=None)
    start = _parse_time(since, "since") if since else end - timedelta(days=days)
    if start is None or end is None or start >= end:
        raise HTTPException(422, "since must be before until")
    owned = _tenant_order_filter(tenant_id)
    production = Order.is_test.is_(False)

    async def count_orders(*where) -> int:
        value = await db.scalar(select(func.count()).select_from(Order).where(
            owned, production, *where))
        return int(value or 0)

    market_where = ([func.upper(Order.address["country"].as_string()) == market]
                    if market else [])
    order_created = await count_orders(
        Order.created_at >= start, Order.created_at < end, *market_where)
    payment_session_created = await count_orders(
        Order.created_at >= start, Order.created_at < end,
        Order.checkout_url != "", *market_where)

    transaction_facts = await merchant_transaction_facts(
        db, tenant_id, start, end, market)
    paid_where = transaction_facts["paid_where"]

    # Source is attribution only, never a money authority. It is exposed for
    # this seller's already-paid orders and empty values remain explicitly
    # unknown instead of being guessed from a referrer.
    platform_tenant = await platform_client.platform_tenant_id(db)
    source_expr = func.coalesce(
        func.nullif(ShopSession.last_utm_source, ""), "unknown")
    source_rows = (await db.execute(
        select(source_expr, func.count())
        .select_from(Order)
        .outerjoin(ShopSession, and_(
            ShopSession.tenant_id == platform_tenant,
            ShopSession.session_id == Order.marketing_session_id))
        .where(*paid_where)
        .group_by(source_expr).order_by(source_expr))).all()
    content_source_rows = (await db.execute(
        select(Order.marketing_content_source_id, func.count())
        .where(*paid_where, Order.marketing_content_source_id != "")
        .group_by(Order.marketing_content_source_id)
        .order_by(Order.marketing_content_source_id))).all()

    # Buyer analytics is RLS-owned by the platform tenant. Bind that authority
    # only around this aggregate, then restore the entry context before return.
    # SQL retains both platform and seller predicates; the ERP facade supplies
    # the latter from its authenticated tenant, never a browser payload.
    postgres = bool(db.bind and db.bind.dialect.name == "postgresql")
    previous_tenant = ""
    if postgres:
        previous_tenant = str(await db.scalar(
            text("SELECT current_setting('app.tenant_id', true)")) or "")
    try:
        await set_tenant_context(db, platform_tenant)
        trusted_browser_where = (
            AnalyticsEvent.tenant_id == platform_tenant,
            AnalyticsEvent.seller_tenant_id == tenant_id,
            AnalyticsEvent.source == "shopfront",
            AnalyticsEvent.source_version == "shopfront:merchant-consent-v2",
            AnalyticsEvent.consent == "granted",
            AnalyticsEvent.env == analytics_environment(),
            AnalyticsEvent.event.in_(
                ("product_view", "add_to_cart", "begin_checkout", "payment_redirect")),
            AnalyticsEvent.occurred_at >= start,
            AnalyticsEvent.occurred_at < end,
        )
        browser_rows = (await db.execute(
            select(AnalyticsEvent.event, func.count()).where(*trusted_browser_where)
            .group_by(AnalyticsEvent.event))).all()
    finally:
        if postgres:
            await set_tenant_context(db, previous_tenant)
    browser_counts = {str(event): int(count or 0) for event, count in browser_rows}

    browser_fact = (
        "仅计 0198 后经 Catalog 商品权属、在售状态及 Platform 营业店铺校验的"
        "同意事件；count 为事件次数，不是去重访客数。")
    if market:
        browser_counts = {}
        browser_fact = (
            "当前 market 筛选只适用于 Order/provider 交易事实；浏览事件没有受控"
            "目的国事实，因此本视图不把未分市场的浏览数冒充为市场漏斗。")
    redirect_fact = (
        "仅计 Order 签发的短期 payment_redirect proof 已验签、绑定真实 order.id "
        "及卖家归属的同意事件；count 为事件次数，不是支付成功。")
    return {
        "tenant_id": tenant_id,
        "window": {"days": days, "start": _iso(start), "end": _iso(end),
                   "timezone": "UTC", "end_exclusive": True,
                   "market": market},
        "stages": [
            {"key": "product_view", "label": "浏览",
             "count": browser_counts.get("product_view", 0),
             "status": "available", "fact_source": "analytics_events.catalog_verified",
             "metric": "events", "reason": browser_fact},
            {"key": "add_to_cart", "label": "加购",
             "count": browser_counts.get("add_to_cart", 0),
             "status": "available", "fact_source": "analytics_events.catalog_verified",
             "metric": "events", "reason": browser_fact},
            {"key": "begin_checkout", "label": "开始结账（浏览器）",
             "count": browser_counts.get("begin_checkout", 0),
             "status": "available", "fact_source": "analytics_events.catalog_verified_checkout",
             "metric": "events", "reason": browser_fact},
            {"key": "order_created", "label": "订单已创建", "count": order_created,
             "status": "available", "fact_source": "order.created_at"},
            {"key": "payment_redirect", "label": "支付跳转（浏览器）",
             "count": browser_counts.get("payment_redirect", 0),
             "status": "available", "fact_source": "analytics_events.order_redirect_proof",
             "metric": "events", "reason": redirect_fact},
            {"key": "payment_session_created", "label": "支付会话已创建",
             "count": payment_session_created, "status": "available",
             "fact_source": "order.checkout_url",
             "reason": "仅表示服务端已生成托管支付会话，不表示买家已跳转或支付成功。"},
            {"key": "paid", "label": "支付已确认",
             "count": transaction_facts["paid_count"],
             "status": "available", "fact_source": "order.paid_at+payment_ref"},
        ],
        "money": {
            "payment_fact": "Order.status（paid 状态集合）+ paid_at + payment_ref；由支付提供方确认后服务端写入",
            "gmv_by_currency": transaction_facts["gmv_by_currency"],
            "refund_fact": "PaymentRefundReceipt.status=succeeded + provider_verified_at（支付提供方退款确认）",
            "refunds_by_currency": transaction_facts["refunds_by_currency"],
            "net_by_currency": transaction_facts["net_by_currency"],
            "dedupe_note": "订单按唯一 Order.id 汇总；退款按不可变 provider/idempotency/order-position 收据汇总，重复回调不新增金额。",
            "currency_note": "GMV、退款、净额按币种分别汇总；净额仅为同币种 GMV - 退款，未做跨币种相加。",
        },
        "attribution": {
            "basis": "已支付订单上的服务端验证 journal 来源；没有来源的订单按 ShopSession.last_utm_source 展示",
            "unknown_label": "unknown",
            "paid_orders_by_source": [
                {"source": str(source or "unknown"), "count": int(count or 0)}
                for source, count in source_rows],
            "paid_orders_by_content": [
                {"source_id": str(source_id), "count": int(count or 0)}
                for source_id, count in content_source_rows],
        },
        "limitations": [
            browser_fact,
            "历史 seller_tenant_id 为空的事件不会回填或猜测商家，并被商家漏斗排除。",
            redirect_fact,
            "支付确认、GMV、退款与净额只使用 Order 和 PaymentRefundReceipt；浏览器事件不参与钱款计算，买家 consent 只约束可选浏览行为。",
            "缺少 paid_at 的历史已支付订单不计入本时间窗口，避免以订单创建时间伪造支付时间。",
        ],
    }


@router.get("/analytics/signals", dependencies=[Depends(verify_internal)])
async def analytics_signals(
        tenant_id: str = Query(..., min_length=1, max_length=36),
        env: str = Query("prod", min_length=1, max_length=8),
        event: str = Query("", max_length=32),
        since: str = "", limit: int = Query(100, ge=1, le=1000), db=Depends(get_db)):
    """Read-only CommerceSignal explanation for ERP/Data API consumers.

    ORDER remains the sole durable authority.  The tenant and environment
    predicates are mandatory; no inventory, price, margin, or fulfilment facts
    are calculated or joined into a signal response here.
    """
    where = [AnalyticsEvent.tenant_id == tenant_id,
             AnalyticsEvent.env == env,
             AnalyticsEvent.source == "shopfront"]
    if event:
        where.append(AnalyticsEvent.event == event)
    if since:
        where.append(AnalyticsEvent.occurred_at >= _parse_time(since, "since"))
    rows = (await db.scalars(select(AnalyticsEvent).where(*where)
                             .order_by(AnalyticsEvent.occurred_at.desc())
                             .limit(limit))).all()
    return {"tenant_id": tenant_id, "env": env, "schema_version": 1,
            "signals": [{
                "id": row.id, "event": row.event,
                "event_version": int(row.event_version or 1),
                "actor_scope": row.actor_scope or "anonymous",
                "session_id": row.session_id or "", "locale": row.locale or "",
                "context": row.context or {}, "payload": row.meta or {},
                "occurred_at": _iso(row.occurred_at), "consent": row.consent,
                "source": row.source, "source_version": row.source_version,
            } for row in rows]}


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
    if any((item.sale_snapshot or {}).get("kind") in {"digital", "subscription"} for item in order_items):
        raise HTTPException(409, "nonphysical order items cannot enter a shipment")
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


@router.get("/after-sales-summary", dependencies=[Depends(verify_internal)])
async def after_sales_summary(
        tenant_id: str = Query(..., min_length=1, max_length=36),
        db=Depends(get_db)):
    """Read-only seller-scoped application counts for ERP readiness."""
    from MAPstore.services.shop_order.after_sales_summary import summarize_after_sales
    return await summarize_after_sales(db, _require_scoped_tenant(tenant_id))


def _return_snapshot(row: ReturnRequest, order: Order | None = None) -> dict:
    from MAPstore.services.shop_order.platform_admin_api import _return_admin

    decided_at = row.approved_at if row.status == "approved" else row.updated_at
    return {
        **_return_admin(row, order=order),
        "tenant_id": row.tenant_id,
        "reviewed_by": row.reviewed_by or "",
        "decision_reason": row.decision_reason or "",
        "operation_key": row.decision_operation_key or "",
        "approved_at": _iso(row.approved_at),
        "updated_at": _iso(row.updated_at),
        "audit": {
            "decision": row.status if row.status in {"approved", "rejected"} else "",
            "actor_id": row.reviewed_by or "",
            "decided_at": _iso(decided_at) if row.status in {"approved", "rejected"} else None,
            "decision_reason": row.decision_reason or "" if row.status in {"approved", "rejected"} else "",
            "operation_key": row.decision_operation_key or "" if row.status in {"approved", "rejected"} else "",
        },
    }


def _validate_return_status(status: str) -> str:
    value = str(status or "").strip()
    if value and value not in {"requested", "approved", "shipped", "received", "refunded", "rejected", "cancelled"}:
        raise HTTPException(422, "invalid return request status")
    return value


@router.get("/return-requests", dependencies=[Depends(verify_internal)])
async def list_return_requests(
        tenant_id: str = Query(..., min_length=1, max_length=36),
        status: str = Query("", max_length=16),
        page: int = Query(1, ge=1, le=100000),
        page_size: int = Query(50, ge=1, le=200),
        db=Depends(get_db)):
    tenant_id = _require_scoped_tenant(tenant_id)
    status = _validate_return_status(status)
    filters = [_tenant_order_filter(tenant_id)]
    if status:
        filters.append(ReturnRequest.status == status)
    total = int(await db.scalar(select(func.count()).select_from(ReturnRequest).join(
        Order, Order.id == ReturnRequest.order_id).where(*filters)) or 0)
    rows = (await db.execute(select(ReturnRequest, Order).join(
        Order, Order.id == ReturnRequest.order_id).where(*filters).order_by(
            ReturnRequest.created_at.desc()).offset((page - 1) * page_size).limit(page_size))).all()
    return {
        "returns": [_return_snapshot(row, order) for row, order in rows],
        "page": page, "page_size": page_size, "total": total,
        "has_more": page * page_size < total,
    }


@router.get("/return-requests/{request_id}", dependencies=[Depends(verify_internal)])
async def return_request_detail(
        request_id: str,
        tenant_id: str = Query(..., min_length=1, max_length=36),
        db=Depends(get_db)):
    tenant_id = _require_scoped_tenant(tenant_id)
    pair = (await db.execute(select(ReturnRequest, Order).join(
        Order, Order.id == ReturnRequest.order_id).where(
            ReturnRequest.id == request_id, _tenant_order_filter(tenant_id)))).one_or_none()
    if not pair:
        raise HTTPException(404, "return request not found")
    row, order = pair
    return _return_snapshot(row, order)


async def _decide_return_request(request_id: str, tenant_id: str,
                                 target: str, req: ReturnDecisionIn, *, db,
                                 internal: InternalServiceContext) -> dict:
    requested_tenant_id = _require_scoped_tenant(tenant_id)
    claim_tenant_id = _require_scoped_tenant(internal.tenant_id)
    if (requested_tenant_id != claim_tenant_id or
            req.actor_id != internal.operator_id):
        raise HTTPException(403, "internal context does not match decision")
    # Query/body identity fields remain compatibility checks only.  The signed
    # claim is the sole authority used for the Order scope and audit actor.
    tenant_id = claim_tenant_id
    pair = (await db.execute(select(ReturnRequest, Order).join(
        Order, Order.id == ReturnRequest.order_id).where(
            ReturnRequest.id == request_id,
            _tenant_order_filter(tenant_id)).with_for_update())).one_or_none()
    if not pair:
        raise HTTPException(404, "return request not found")
    row, order = pair
    decision_reason = req.decision_reason
    operation_key = req.operation_key.strip() or f"order:return:{request_id}:{target}"
    if row.status != "requested":
        if (row.status == target and
                row.decision_operation_key == operation_key and
                row.decision_reason == decision_reason):
            return {"ok": True, "idempotent": True, **_return_snapshot(row, order)}
        raise HTTPException(409, f"return request is already {row.status}")
    from MAPstore.services.shop_order.platform_admin_api import _guard_return_transition
    _guard_return_transition(row.status, target)
    if target == "approved":
        address = req.return_address or row.return_address or {}
        if not address:
            raise HTTPException(400, "return_address required so the buyer knows where to ship the goods back")
        row.return_address = address
        row.approved_at = datetime.utcnow()
    if req.note.strip():
        row.note = req.note.strip()
    row.status = target
    row.reviewed_by = internal.operator_id
    row.decision_reason = decision_reason
    row.decision_operation_key = operation_key
    row.updated_at = datetime.utcnow()
    await db.commit()
    return {"ok": True, "idempotent": False, **_return_snapshot(row, order)}


@router.post("/return-requests/{request_id}/approve", dependencies=[Depends(verify_internal)])
async def approve_return_request(
        request_id: str, req: ReturnDecisionIn,
        tenant_id: str = Query(..., min_length=1, max_length=36),
        internal: InternalServiceContext = Depends(verify_after_sales_internal),
        db=Depends(get_db)):
    return await _decide_return_request(
        request_id, tenant_id, "approved", req, db=db, internal=internal)


@router.post("/return-requests/{request_id}/reject", dependencies=[Depends(verify_internal)])
async def reject_return_request(
        request_id: str, req: ReturnDecisionIn,
        tenant_id: str = Query(..., min_length=1, max_length=36),
        internal: InternalServiceContext = Depends(verify_after_sales_internal),
        db=Depends(get_db)):
    return await _decide_return_request(
        request_id, tenant_id, "rejected", req, db=db, internal=internal)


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
                        internal: InternalServiceContext = Depends(
                            verify_after_sales_internal),
                        db=Depends(get_db)):
    """Resolve non-money refund decisions only.

    ``approved`` used to be accepted here and only changed the request row.
    That made the ERP approval screen report a completed refund without an
    actual provider refund.  All approvals must now use the dedicated
    ``/approve`` RPC below, which is owned by Order and proves Stripe/Waffo
    success before the local approval state is committed.
    """
    if req.status == "approved":
        raise HTTPException(
            409,
            "use the refund approval endpoint to execute the payment refund",
        )
    requested_tenant_id = _require_scoped_tenant(tenant_id)
    claim_tenant_id = _require_scoped_tenant(internal.tenant_id)
    if (requested_tenant_id != claim_tenant_id or
            req.actor_id != internal.operator_id):
        raise HTTPException(403, "internal context does not match decision")
    # Query/body identity fields remain compatibility checks only.  The signed
    # claim is the sole authority used for the Order scope and audit actor.
    tenant_id = claim_tenant_id
    row = await db.scalar(select(RefundRequest).join(
        Order, Order.id == RefundRequest.order_id).where(
            RefundRequest.id == request_id, _tenant_order_filter(tenant_id))
        .with_for_update())
    if not row:
        raise HTTPException(404, "refund request not found")
    decision_reason = req.decision_reason
    operation_key = req.operation_key.strip() or f"order:refund:{request_id}:{req.status}"
    if row.status != "pending":
        if (row.status == req.status and
                row.decision_operation_key == operation_key and
                row.decision_reason == decision_reason):
            return {"ok": True, "idempotent": True, **_refund_snapshot(row)}
        raise HTTPException(409, f"refund request is already {row.status}")
    row.status = req.status
    row.reviewed_by = internal.operator_id
    row.reviewed_at = datetime.utcnow()
    row.decision_reason = decision_reason
    row.decision_operation_key = operation_key
    if req.refund_id:
        row.refund_id = req.refund_id
    await db.commit()
    return {"ok": True, "idempotent": False, **_refund_snapshot(row)}


async def approve_refund_request(request_id: str, req: RefundApprovalIn,
                                 tenant_id: str, *, db,
                                 internal: InternalServiceContext) -> dict:
    """Execute and record a buyer-requested refund in the Order authority.

    The provider call, order money state, settlement reversal, inventory
    re-stock, and refund-request approval share this Order-owned transaction.
    If a provider refund succeeds immediately before the database commit
    fails, ``execute_order_refund`` reuses its stable provider idempotency key
    on retry; a duplicate chargeback is therefore not created.
    """
    requested_tenant_id = _require_scoped_tenant(tenant_id)
    claim_tenant_id = _require_scoped_tenant(internal.tenant_id)
    if (requested_tenant_id != claim_tenant_id or
            req.actor_id != internal.operator_id):
        raise HTTPException(403, "internal context does not match decision")
    tenant_id = claim_tenant_id
    pair = (await db.execute(select(RefundRequest, Order).join(
        Order, Order.id == RefundRequest.order_id).where(
            RefundRequest.id == request_id,
            _tenant_order_filter(tenant_id)).with_for_update())).one_or_none()
    if not pair:
        raise HTTPException(404, "refund request not found")
    row, order = pair
    decision_reason = req.decision_reason
    operation_key = req.operation_key.strip() or f"order:refund:{request_id}:approved"
    if row.status != "pending":
        # An acknowledged approval is safely retryable.  A legacy row marked
        # approved without a provider id is intentionally fail-closed instead
        # of being presented as a completed refund.
        if (row.status == "approved" and row.refund_id and
                row.decision_operation_key == operation_key and
                row.decision_reason == decision_reason):
            return {"ok": True, "idempotent": True, **_refund_snapshot(row)}
        if row.status == "approved":
            raise HTTPException(
                409,
                "approved refund request lacks a payment refund; manual remediation required",
            )
        raise HTTPException(409, f"refund request is already {row.status}")

    from MAPstore.services.shop_order.refund_service import execute_order_refund
    from MAPstore.backend.platform_services.payment import PaymentError
    try:
        refund, _ = await execute_order_refund(
            db, order, int(row.amount_cents or 0))
    except PaymentError as exc:
        raise HTTPException(502, f"refund failed: {exc}") from exc

    # ``execute_order_refund`` only returns after a terminal successful
    # provider result.  Never write an approval or provider id before it.
    row.refund_id = str(refund.get("id") or "")
    if not row.refund_id:
        raise HTTPException(502, "payment provider did not return a refund id")
    row.status = "approved"
    row.reviewed_by = internal.operator_id
    row.reviewed_at = datetime.utcnow()
    row.decision_reason = decision_reason
    row.decision_operation_key = operation_key
    await db.commit()

    # Mail is non-critical and self-contained; it cannot turn a successful
    # financial operation into an error response.
    from MAPstore.backend.platform_services.shop_mail import notify_refund_result
    await notify_refund_result(db, order, True)
    return {"ok": True, "idempotent": False,
            **_refund_snapshot(row, order_no=order.order_no)}


@router.post("/refund-requests/{request_id}/approve", dependencies=[Depends(verify_internal)])
async def approve_refund(request_id: str, req: RefundApprovalIn,
                         tenant_id: str = Query(..., min_length=1, max_length=36),
                         internal: InternalServiceContext = Depends(
                             verify_after_sales_internal),
                         db=Depends(get_db)):
    """Authenticated ERP RPC for the only valid refund approval path."""
    return await approve_refund_request(
        request_id, req, tenant_id, db=db, internal=internal)


async def _execute_direct_refund(order_id: str, req: OrderRefundIn,
                                 tenant_id: str, db):
    """Order-owned money operation after the caller's route authorization."""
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


@router.post("/{order_id}/refund", dependencies=[Depends(verify_internal)])
async def refund_order(order_id: str, req: OrderRefundIn,
                       tenant_id: str = Query(..., min_length=1, max_length=36),
                       internal: InternalServiceContext = Depends(
                           verify_after_sales_internal),
                       db=Depends(get_db)):
    """ERP direct refund requires signed tenant, actor, amount, and nonce."""
    if (internal.amount_cents is None or
            internal.amount_cents != req.amount_cents or
            _require_scoped_tenant(internal.tenant_id) !=
            _require_scoped_tenant(tenant_id)):
        raise HTTPException(403, "internal context does not match refund")
    return await _execute_direct_refund(order_id, req, internal.tenant_id, db)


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
    return await seller_balance(db, _require_scoped_tenant(tenant_id))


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
                                  req.method, req.account_info, req.note,
                                  currency=req.currency)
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
    config = row.config if isinstance(row.config, dict) else {}
    return {
        "id": row.id, "tenant_id": row.tenant_id, "code": row.code,
        "display_name": row.display_name or "", "kind": row.kind or "wallet",
        "countries": list(row.countries or []),
        "currencies": list(row.currencies or []), "cod": bool(row.cod),
        "enabled": bool(row.enabled),
        "config": _redact_sensitive_config(config),
    }


def _payment_method_route_status(row, acquirer, *, country: str,
                                 currency: str) -> tuple[bool, str]:
    """Resolve one ERP registry row through Order's live payment route.

    The registry is a declaration, while ``PaymentChannel`` and its decrypted
    provider credentials are Order-owned.  Keep this decision here so ERP
    never guesses whether a local method is actually selectable at checkout.
    """
    if bool(row.cod) or row.code == "cod":
        return False, "cod_settlement_not_implemented"
    config = row.config if isinstance(row.config, dict) else {}
    provider = str(config.get("provider") or "").strip().lower()
    declared_method = str(config.get("provider_method") or row.code).strip().lower()
    if not provider:
        return False, "provider_not_bound"
    # The public checkout contract uses the registry code itself; aliases
    # would make ERP look healthy while checkout omits the row.
    if declared_method != row.code:
        return False, "provider_method_alias_unsupported"
    if not country or not currency:
        return False, "route_scope_required"
    if (acquirer is None or not bool(acquirer.available())
            or getattr(acquirer, "provider", "stub") == "stub"):
        return False, "no_online_acquirer"
    if provider != getattr(acquirer, "provider", ""):
        return False, "provider_not_selected"
    if row.code not in set(acquirer.supported_methods(country)):
        return False, "provider_method_unsupported"
    return True, "routable"


def _tax_rule_snapshot(row) -> dict:
    return {
        "id": row.id, "tenant_id": row.tenant_id,
        "country": row.country, "regime": row.regime,
        "rate_bps": int(row.rate_bps or 0),
        "de_minimis_cents": int(row.de_minimis_cents or 0),
        "registration_threshold_cents": int(row.registration_threshold_cents or 0),
        "reverse_charge": bool(row.reverse_charge),
        "invoice_required": bool(row.invoice_required),
        "effective_from": _iso(row.effective_from),
        "effective_to": _iso(row.effective_to),
        "active": bool(row.active), "notes": row.notes or "",
    }


@router.put("/payment-methods", dependencies=[Depends(verify_internal)])
async def upsert_payment_method_internal(
        req: PaymentMethodUpsertIn,
        tenant_id: str = Query(..., min_length=1, max_length=36),
        db=Depends(get_db)):
    from MAPstore.backend.domain.e4_apac import PAYMENT_METHODS, PaymentMethod
    tenant_id = _require_scoped_tenant(tenant_id)
    if req.code not in PAYMENT_METHODS:
        raise HTTPException(422, "unknown payment method")
    _reject_sensitive_config(req.config, path="payment_method.config")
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
    tenant_id = _require_scoped_tenant(tenant_id)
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


@router.get("/payment-methods/availability", dependencies=[Depends(verify_internal)])
async def list_payment_method_availability_internal(
        tenant_id: str = Query(..., min_length=1, max_length=36),
        country: str = Query(..., min_length=2, max_length=2),
        currency: str = Query(..., min_length=3, max_length=3),
        cod: bool | None = None,
        db=Depends(get_db)):
    """Return only Order-authoritative, destination-scoped method verdicts.

    This deliberately does not disclose decrypted channel configuration.  A
    route is available only when the exact acquirer selected for the supplied
    country/currency supports the stored registry code.
    """
    from MAPstore.backend.domain.e4_apac import PaymentMethod
    from MAPstore.backend.platform_services.payment import get_payment_provider

    tenant_id = _require_scoped_tenant(tenant_id)
    country = country.strip().upper()
    currency = currency.strip().upper()
    if not re.fullmatch(r"[A-Z]{2}", country):
        raise HTTPException(422, "country must use ISO-3166 alpha-2")
    if not re.fullmatch(r"[A-Z]{3}", currency):
        raise HTTPException(422, "currency must use ISO-4217 alpha-3")
    rows = (await db.scalars(select(PaymentMethod).where(
        PaymentMethod.tenant_id == tenant_id,
        PaymentMethod.enabled.is_(True)))).all()
    try:
        acquirer = await get_payment_provider(
            db, country=country, currency=currency)
    except Exception:  # provider detail is intentionally not exposed to ERP
        log.warning("payment route lookup failed tenant=%s country=%s",
                    tenant_id, country, exc_info=True)
        acquirer = None
    out = []
    for row in rows:
        if row.countries and country not in row.countries:
            continue
        if row.currencies and currency not in row.currencies:
            continue
        if cod is not None and bool(row.cod) is not cod:
            continue
        available, availability = _payment_method_route_status(
            row, acquirer, country=country, currency=currency)
        out.append({**_payment_method_snapshot(row), "available": available,
                    "availability": availability,
                    "selected_provider": (
                        getattr(acquirer, "provider", "") if acquirer else ""),
                    "route_country": country, "route_currency": currency})
    return {"methods": out}


@router.put("/tax-rules", dependencies=[Depends(verify_internal)])
async def upsert_tax_rule_internal(
        req: TaxRuleUpsertIn,
        tenant_id: str = Query(..., min_length=1, max_length=36),
        db=Depends(get_db)):
    from MAPstore.backend.domain.e4_apac import ApacTaxRule, TAX_REGIMES
    tenant_id = _require_scoped_tenant(tenant_id)
    if req.regime not in TAX_REGIMES:
        raise HTTPException(422, "unknown tax regime")
    country = req.country.upper()
    expected_regimes = {
        "JP": "jct", "AU": "au_gst", "SG": "sg_gst",
        "KR": "kr_vat", "MY": "my_sst",
    }
    if expected_regimes.get(country) != req.regime:
        raise HTTPException(422, "tax regime does not match country")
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
    row.effective_from = _parse_time(req.effective_from, "effective_from")
    row.effective_to = _parse_time(req.effective_to, "effective_to")
    if (row.effective_from and row.effective_to
            and row.effective_to <= row.effective_from):
        raise HTTPException(422, "effective_to must be after effective_from")
    row.active = req.active
    row.notes = req.notes
    await db.commit()
    return _tax_rule_snapshot(row)


@router.get("/tax-rules", dependencies=[Depends(verify_internal)])
async def list_tax_rules_internal(
        tenant_id: str = Query(..., min_length=1, max_length=36),
        country: str = "", regime: str = "", db=Depends(get_db)):
    from MAPstore.backend.domain.e4_apac import ApacTaxRule
    tenant_id = _require_scoped_tenant(tenant_id)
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
        await db.rollback()
        raise
    except ValueError as exc:
        await db.rollback()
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
        order_item_id=req.order_item_id, qty=req.qty, reason=req.reason,
        operation_key=req.idempotency_key)
    return {"ok": True, "child_order_id": child.id}


@router.post("/merge", dependencies=[Depends(verify_internal)])
async def merge_orders_operation(req: OrderMergeIn,
                                 tenant_id: str = Query(..., min_length=1, max_length=36),
                                 actor_id: str = Query("", max_length=36),
                                 actor_kind: str = Query("user", pattern="^(user|agent)$"),
                                 db=Depends(get_db)):
    main = await _run_order_operation(
        db, merge_orders, tenant_id=tenant_id, actor_id=actor_id,
        actor_kind=actor_kind, order_ids=req.order_ids, reason=req.reason,
        operation_key=req.idempotency_key)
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
        replacement_product_id=req.replacement_product_id,
        replacement_variant_id=req.replacement_variant_id,
        reason=req.reason, operation_key=req.idempotency_key)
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
        order_item_id=req.order_item_id, qty=req.qty, reason=req.reason,
        operation_key=req.idempotency_key)
    return {"ok": True, "child_order_id": child.id}


# Keep the only generic two-segment order route registered last.  Starlette
# matches routes in registration order; the explicit static collection routes
# above must remain visibly ahead of this dynamic fallback as the internal
# surface grows.
router.add_api_route(
    "/{order_id}/detail", order_detail, methods=["GET"],
    dependencies=[Depends(verify_internal)], tags=["internal-erp-orders"])
