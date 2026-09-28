"""order 域内部端点：供 catalog（评价资格）与 support（工单挂单/访客验证）
经 service_client 跨库取数。

仅服务间可调（X-Internal-Token）；/internal/* 不进 Ingress。
"""
import hashlib
import logging
import secrets
from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import and_, case, func, insert, or_, select, update
from sqlalchemy.exc import IntegrityError

from MAPstore.core.config import settings
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ORDER
from MAPstore.backend.domain.commerce_order_models import (ProcessedWebhookEvent,
                                                           ShopPromoRule,
                                                           Order, OrderItem,
                                                           ShippingZone,
                                                           TaxRule)

log = logging.getLogger("api.shop.order.internal")
router = APIRouter(prefix="/internal/orders", tags=["internal"])
get_db = get_db_for(ORDER)

PAID_ORDER_STATUSES = frozenset({
    "paid", "processing", "partially_shipped", "shipped", "delivered",
    "partially_refunded", "refunded", "completed",
})


def _order_has_payment_fact(order: Order) -> bool:
    """Payment fact from Order authority; never from a review request field."""
    return bool(order.paid_at) or order.status in PAID_ORDER_STATUSES

# A process can die after an idempotent ORDER mutation has committed but before
# its receipt outcome is marked. Do not let that narrow crash window strand a
# signed Stripe event forever; immediate retries remain blocked, while a later
# delivery can recover the lease after this conservative interval.
_WEBHOOK_PROCESSING_LEASE = timedelta(minutes=10)


def verify_internal(request: Request,
                    x_internal_token: str = Header(default="")):
    from MAPstore.core.service_credentials import require_commerce_service_request
    require_commerce_service_request(request, x_internal_token)


def _merchant_order_filter(tenant_id: str):
    """Seller ownership predicate for the narrow Merchant read RPC."""
    return or_(
        Order.seller_tenant_id == tenant_id,
        and_(Order.seller_tenant_id == "", Order.tenant_id == tenant_id),
    )


def _merchant_order_snapshot(order: Order) -> dict:
    """Stable value DTO for Merchant Open API order list reads."""
    return {
        "id": order.id,
        "tenant_id": order.tenant_id,
        "seller_tenant_id": order.seller_tenant_id or order.tenant_id,
        "order_no": order.order_no,
        "parent_order_id": order.parent_order_id or "",
        "order_kind": order.order_kind or "original",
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
        "paid_at": order.paid_at.isoformat() if order.paid_at else None,
        "created_at": order.created_at.isoformat() if order.created_at else None,
        "updated_at": order.updated_at.isoformat() if order.updated_at else None,
    }


def _order_brief_snapshot(order: Order) -> dict:
    """Narrow cross-domain order identity/status DTO."""
    return {
        "id": order.id,
        "order_no": order.order_no,
        "tenant_id": order.tenant_id,
        "seller_tenant_id": order.seller_tenant_id or order.tenant_id,
        "total_cents": order.total_cents,
        "currency": order.currency,
        "user_id": order.user_id or "",
        "guest_email": order.guest_email or "",
        "status": order.status,
    }


class GuestVerifyIn(BaseModel):
    order_no: str = Field(min_length=1, max_length=64)
    token: str = Field(min_length=1, max_length=128)


class OrderIdsIn(BaseModel):
    order_ids: list[str] = Field(min_length=1, max_length=500)


class WebhookClaimIn(BaseModel):
    provider: str = Field(min_length=1, max_length=32)
    event_id: str = Field(min_length=1, max_length=128)
    event_type: str = Field(default="", max_length=128)
    # These optional fields let the verified Stripe boundary persist an
    # evidence receipt while preserving the older generic internal claim RPC.
    # The RPC itself remains internal-token protected; public traffic only
    # reaches this model after the provider verifier has accepted the bytes.
    payload_sha256: str = Field(default="", max_length=64)
    verified_at: datetime | None = None
    order_id: str = Field(default="", max_length=36)
    order_no: str = Field(default="", max_length=64)
    checkout_session_id: str = Field(default="", max_length=128)
    payment_ref: str = Field(default="", max_length=128)
    refund_ref: str = Field(default="", max_length=128)


def _receipt_text(value: object, limit: int) -> str:
    """Bound provider-derived identifiers before they reach durable evidence."""
    return str(value or "").strip()[:limit]


def _stripe_refund_reference(obj: dict) -> str:
    """Best-effort refund object id from a signed Stripe charge payload."""
    raw_direct = obj.get("refund")
    direct = _receipt_text(
        raw_direct.get("id") if isinstance(raw_direct, dict) else raw_direct,
        128)
    if direct:
        return direct
    refunds = obj.get("refunds") or {}
    rows = refunds.get("data") if isinstance(refunds, dict) else refunds
    if not isinstance(rows, list):
        return ""
    # Stripe's charge list is chronological; the newest refund is the best
    # correlation for this delivery, and still cannot overwrite a first
    # receipt on duplicate delivery.
    for item in reversed(rows):
        if isinstance(item, dict):
            candidate = _receipt_text(item.get("id"), 128)
            if candidate:
                return candidate
    return ""


def _stripe_refund_amount(obj: dict, refund_ref: str) -> int | None:
    """Return the signed event's individual refund amount, never raw data."""
    direct = obj.get("refund")
    if isinstance(direct, dict):
        direct_id = _receipt_text(direct.get("id"), 128)
        amount = direct.get("amount")
        if (direct_id == refund_ref and isinstance(amount, int)
                and not isinstance(amount, bool) and amount > 0):
            return amount
    refunds = obj.get("refunds") or {}
    rows = refunds.get("data") if isinstance(refunds, dict) else refunds
    if not isinstance(rows, list):
        return None
    for item in reversed(rows):
        if not isinstance(item, dict):
            continue
        item_id = _receipt_text(item.get("id"), 128)
        amount = item.get("amount")
        if (item_id == refund_ref and isinstance(amount, int)
                and not isinstance(amount, bool) and amount > 0):
            return amount
    return None


async def _receipt_order_id(db, order_no: str, payment_ref: str) -> str:
    """Resolve an ORDER id when a verified Stripe event carries a reference.

    The checkout event normally has ``metadata.order_no``; refund/dispute
    events normally only have the PaymentIntent.  This is evidence-only -- a
    failed lookup must not turn a non-shop Stripe event into a money mutation.
    """
    try:
        order = None
        if order_no:
            order = await db.scalar(select(Order).where(
                Order.order_no == order_no))
        if not order and payment_ref:
            order = await db.scalar(select(Order).where(or_(
                Order.payment_ref == payment_ref,
                Order.waffo_order_id == payment_ref,
            )))
    except AttributeError:
        # Lightweight unit doubles exercise the handler's retry semantics
        # without an ORM session. Production DB failures must still propagate.
        return ""
    return _receipt_text(getattr(order, "id", ""), 36)


async def _stripe_receipt_claim(event: dict, norm: dict, payload: bytes,
                                db) -> WebhookClaimIn:
    """Turn an already verified Stripe payload into secret-free receipt facts."""
    data = event.get("data") if isinstance(event, dict) else {}
    obj = data.get("object") if isinstance(data, dict) else {}
    obj = obj if isinstance(obj, dict) else {}
    event_type = _receipt_text(
        event.get("type") if isinstance(event, dict) else "", 64)
    order_no = _receipt_text(
        norm.get("order_ref") or (obj.get("metadata") or {}).get("order_no"),
        64)
    payment_ref = _receipt_text(
        norm.get("payment_ref") or obj.get("payment_intent"), 128)
    checkout_session_id = ""
    if event_type.startswith("checkout.session."):
        checkout_session_id = _receipt_text(obj.get("id"), 128)
    return WebhookClaimIn(
        provider="stripe_shop",
        event_id=_receipt_text(norm.get("event_id"), 128),
        event_type=event_type,
        payload_sha256=hashlib.sha256(payload).hexdigest(),
        verified_at=datetime.utcnow(),
        order_id=await _receipt_order_id(db, order_no, payment_ref),
        order_no=order_no,
        checkout_session_id=checkout_session_id,
        payment_ref=payment_ref,
        refund_ref=_stripe_refund_reference(obj),
    )


@router.get("/products/{product_id}/open-orders",
            dependencies=[Depends(verify_internal)])
async def product_open_orders(product_id: str, db=Depends(get_db)):
    """Deletion guard DTO owned by Order.

    A Catalog product cannot be hard-deleted while a non-final order item still
    refers to it: later cancellation/refund and inventory reconciliation need
    that immutable order reference.  The answer is intentionally just a
    boolean so Catalog never receives ORDER ORM rows.
    """
    count = await db.scalar(
        select(func.count()).select_from(OrderItem)
        .join(Order, Order.id == OrderItem.order_id)
        .where(OrderItem.product_id == product_id,
               Order.status.notin_(("cancelled", "refunded", "delivered"))))
    return {"has_open_orders": bool(count), "open_order_count": int(count or 0)}


@router.get("/variants/{variant_id}/open-orders",
            dependencies=[Depends(verify_internal)])
async def variant_open_orders(variant_id: str, db=Depends(get_db)):
    """Deletion guard DTO owned by Order.

    A Catalog SKU cannot be hard-deleted while a non-final order item still
    refers to it: later cancellation/refund and inventory reconciliation need
    that immutable order reference.  The answer is intentionally just a
    boolean so Catalog never receives ORDER ORM rows.
    """
    count = await db.scalar(
        select(func.count()).select_from(OrderItem)
        .join(Order, Order.id == OrderItem.order_id)
        .where(OrderItem.variant_id == variant_id,
               Order.status.notin_(("cancelled", "refunded", "delivered"))))
    return {"has_open_orders": bool(count), "open_order_count": int(count or 0)}


@router.post("/webhook-events/claim",
             dependencies=[Depends(verify_internal)])
async def claim_webhook_event(req: WebhookClaimIn, db=Depends(get_db)):
    """Atomically claim one provider delivery and retain replay evidence.

    A unique receipt row gives the first verified delivery the only business
    processing lease.  Duplicate delivery counters are incremented by SQL,
    not read-modify-write in Python, so concurrent Stripe retries cannot lose
    evidence.  A retryable handler failure is the sole reclaimable state.
    """
    now_at = datetime.utcnow()
    verified = req.verified_at is not None
    first_delivery = {
        "provider": req.provider,
        "event_id": req.event_id,
        "event_type": _receipt_text(req.event_type, 64),
        "payload_sha256": _receipt_text(req.payload_sha256, 64),
        "verified_at": req.verified_at,
        "order_id": req.order_id,
        "order_no": req.order_no,
        "checkout_session_id": req.checkout_session_id,
        "payment_ref": req.payment_ref,
        "refund_ref": req.refund_ref,
        "processing_outcome": "processing" if verified else "claimed",
        "delivery_count": 1,
        "duplicate_count": 0,
        "payload_mismatch_count": 0,
        "processing_started_at": req.verified_at if verified else None,
        "last_seen_at": req.verified_at or now_at,
        "last_error": "",
        "created_at": now_at,
    }
    try:
        # Core INSERT avoids parking a duplicate ORM object in a long-lived
        # session identity map before the unique-key race is resolved.
        await db.execute(insert(ProcessedWebhookEvent).values(**first_delivery))
        await db.commit()
        return {"claimed": True, "duplicate": False}
    except IntegrityError:
        await db.rollback()
        # Only a pre-existing provider/event receipt is a safe duplicate.
        # Treating another integrity failure (schema drift, an unexpected
        # constraint, etc.) as an ACK would silently lose a paid event.
        existing = await db.get(ProcessedWebhookEvent,
                                (req.provider, req.event_id))
        if existing is None:
            raise
    # Preserve the first accepted digest/correlation facts.  A signature can
    # be valid after an endpoint-secret rotation, but Stripe must never reuse
    # an event id for different bytes; record that anomaly without replaying
    # the event's business effect.
    existing_digest = func.coalesce(ProcessedWebhookEvent.payload_sha256, "")
    update_values = {
        "delivery_count": ProcessedWebhookEvent.delivery_count + 1,
        "duplicate_count": ProcessedWebhookEvent.duplicate_count + 1,
        "last_seen_at": now_at,
    }
    if req.payload_sha256:
        update_values["payload_mismatch_count"] = case(
            (and_(existing_digest != "",
                  existing_digest != req.payload_sha256),
             ProcessedWebhookEvent.payload_mismatch_count + 1),
            else_=ProcessedWebhookEvent.payload_mismatch_count,
        )
    await db.execute(update(ProcessedWebhookEvent).where(
        ProcessedWebhookEvent.provider == req.provider,
        ProcessedWebhookEvent.event_id == req.event_id,
    ).values(**update_values))
    await db.commit()
    receipt = await db.get(ProcessedWebhookEvent,
                           (req.provider, req.event_id),
                           populate_existing=True)
    stored_digest = _receipt_text(
        getattr(receipt, "payload_sha256", ""), 64)
    payload_mismatch = bool(req.payload_sha256
                            and stored_digest != req.payload_sha256)
    if (verified and receipt and not payload_mismatch
            and stored_digest == req.payload_sha256):
        # A 500 is immediately retryable.  A worker/process crash after an
        # idempotent business commit but before receipt completion is also
        # recoverable after a bounded lease.  Keep fresh ``processing`` rows
        # non-reclaimable so ordinary concurrent Stripe retries never execute
        # the handler twice.
        lease_expired_at = now_at - _WEBHOOK_PROCESSING_LEASE
        stale_processing = (
            receipt.processing_outcome == "processing"
            and receipt.processing_started_at is not None
            and receipt.processing_started_at <= lease_expired_at
        )
        reclaimed = await db.execute(update(ProcessedWebhookEvent).where(
            ProcessedWebhookEvent.provider == req.provider,
            ProcessedWebhookEvent.event_id == req.event_id,
            or_(
                ProcessedWebhookEvent.processing_outcome == "retryable_failure",
                and_(
                    ProcessedWebhookEvent.processing_outcome == "processing",
                    ProcessedWebhookEvent.processing_started_at.is_not(None),
                    ProcessedWebhookEvent.processing_started_at <= lease_expired_at,
                ),
            ),
        ).values(processing_outcome="processing", processing_started_at=now_at,
                 processed_at=None, last_error=""))
        await db.commit()
        if getattr(reclaimed, "rowcount", 0) == 1:
            return {"claimed": True, "duplicate": True, "reclaimed": True,
                    "reclaimed_stale_processing": stale_processing}
    return {"claimed": False, "duplicate": True,
            "payload_mismatch": payload_mismatch}


async def _finish_webhook_receipt(db, event_id: str, outcome: str) -> None:
    """Mark a verified Stripe receipt after its idempotent business handler."""
    await db.execute(update(ProcessedWebhookEvent).where(
        ProcessedWebhookEvent.provider == "stripe_shop",
        ProcessedWebhookEvent.event_id == event_id,
    ).values(processing_outcome=outcome, processed_at=datetime.utcnow(),
             last_error=""))
    await db.commit()


async def _mark_webhook_receipt_retryable(db, event_id: str) -> None:
    """Keep a verified failed delivery durable and eligible for a real retry."""
    await db.execute(update(ProcessedWebhookEvent).where(
        ProcessedWebhookEvent.provider == "stripe_shop",
        ProcessedWebhookEvent.event_id == event_id,
    ).values(processing_outcome="retryable_failure", processed_at=None,
             processing_started_at=None, last_error="handler_failed"))
    await db.commit()


@router.post("/maintenance/poll-tracking",
             dependencies=[Depends(verify_internal)])
async def poll_tracking():
    from MAPstore.services.shop_order.tracking_poll import poll_shop_tracking
    return {"updated": await poll_shop_tracking()}


@router.post("/payment/stripe-webhook",
             dependencies=[Depends(verify_internal)])
async def stripe_webhook(request: Request, db=Depends(get_db)):
    from MAPstore.backend.platform_services.payment import (PaymentError,
                                                            instantiate_provider)
    from MAPstore.services.shop_order.api import (confirm_shop_order,
        notify_stripe_dispute, reconcile_stripe_refund)
    provider = instantiate_provider("stripe")
    payload = await request.body()
    try:
        event = provider.verify_webhook(
            payload, request.headers.get("stripe-signature", ""))
    except PaymentError:
        return Response("Invalid signature", status_code=400)
    if not event:
        return Response("OK")
    norm = provider.normalize_webhook_event(event)
    event_id = _receipt_text(norm.get("event_id"), 128)
    if not event_id or len(str(norm.get("event_id") or "")) > 128:
        # Genuine Stripe Events always have an id.  A signed-but-idless body
        # cannot participate in the database idempotency claim and must not
        # mutate payment state.
        return Response("Missing event id", status_code=400)
    claimed = False
    try:
        receipt_claim = await _stripe_receipt_claim(event, norm, payload, db)
        claimed_result = await claim_webhook_event(receipt_claim, db)
        claimed = bool(claimed_result["claimed"])
        if not claimed:
            return Response("OK")
        kind = norm.get("kind", "")
        outcome = "ignored"
        from MAPstore.services.shop_order.subscriptions import handle_subscription_event
        subscription_handled = await handle_subscription_event(db, event)
        if subscription_handled:
            outcome = "processed"
        elif (kind == "checkout_completed"
                and str(norm.get("order_ref") or "").startswith("SHOP-")):
            # The Stripe event carries the authoritative amount/currency paid.
            # Forward both so Order can fail closed before changing status;
            # retain the old call shape for custom/legacy normalizers.
            if "amount_cents" in norm and "currency" in norm:
                confirmed = await confirm_shop_order(
                    db, norm["order_ref"], norm.get("payment_ref", ""),
                    amount_cents=norm["amount_cents"],
                    currency=norm["currency"])
            else:
                confirmed = await confirm_shop_order(
                    db, norm["order_ref"], norm.get("payment_ref", ""))
            if not confirmed:
                # Do not acknowledge a paid event that could not be reconciled
                # to the persisted order. The exception handler retains a
                # verified, retryable receipt so Stripe can redeliver without
                # losing the signature/replay evidence.
                raise RuntimeError(
                    f"Stripe payment did not reconcile: {norm['order_ref']}")
            outcome = "processed"
        elif kind in {"refund", "refund_object"}:
            data = event.get("data") if isinstance(event, dict) else {}
            obj = data.get("object") if isinstance(data, dict) else {}
            obj = obj if isinstance(obj, dict) else {}
            if kind == "refund_object" and receipt_claim.order_id:
                from MAPstore.services.shop_order.stripe_refund_readback import refunds_for_verified_refund
                obj, refunds = await refunds_for_verified_refund(event)
                norm = {**norm, "total_cents": obj.get("amount", 0)}
            elif not receipt_claim.refund_ref and receipt_claim.order_id:
                from MAPstore.services.shop_order.stripe_refund_readback import refunds_for_signed_charge
                refunds = await refunds_for_signed_charge(event)
            elif kind == "refund_object":
                refunds = []
            else:
                refunds = [{"id": receipt_claim.refund_ref,
                            "amount": _stripe_refund_amount(obj, receipt_claim.refund_ref),
                            "cumulative": norm.get("amount_cents", 0)}]
            reconciled = ""
            for refund in refunds:
                reconciled = await reconcile_stripe_refund(
                    db, norm.get("payment_ref", ""),
                    refund["cumulative"], norm.get("total_cents", 0),
                    provider_refund_id=refund["id"],
                    refund_amount_cents=refund["amount"],
                    currency=_receipt_text(obj.get("currency"), 8),
                    verified_webhook_event_id=receipt_claim.event_id,
                    webhook_verified_at=receipt_claim.verified_at)
            outcome = "processed" if reconciled else "ignored"
        elif kind == "dispute":
            notified = await notify_stripe_dispute(
                db, norm.get("payment_ref", ""),
                norm.get("dispute_ref", ""), norm.get("reason", ""))
            outcome = "processed" if notified else "ignored"
        await _finish_webhook_receipt(db, event_id, outcome)
    except Exception:
        # Claiming before business handling closes the duplicate window, but a
        # failed handler must remain retryable. Roll back uncommitted order
        # mutations, retain a verified failure receipt, then let FastAPI return
        # 500 so Stripe retries. Handler functions that already committed
        # remain protected by their own state/amount idempotency.
        if claimed and event_id:
            try:
                await db.rollback()
                await _mark_webhook_receipt_retryable(db, event_id)
            except Exception:  # noqa: BLE001 - preserve the original failure
                log.exception("failed to record Stripe webhook retry %s",
                              event_id)
        raise
    return Response("OK")


class PromoRuleIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=36)
    name: str = Field(min_length=1, max_length=128)
    kind: str = Field(min_length=1, max_length=32)
    payload: dict = Field(default_factory=dict)
    stack_group: str = Field(default="", max_length=64)
    exclusive: bool = False
    starts_at: str | None = None
    ends_at: str | None = None
    priority: int = Field(default=100, ge=0)
    active: bool = True


class PromoActiveIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=36)
    active: bool


class PromoRuleUpdateIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=36)
    expected_version: int = Field(ge=1)
    name: str = Field(min_length=1, max_length=128)
    kind: str = Field(min_length=1, max_length=32)
    payload: dict = Field(default_factory=dict)
    stack_group: str = Field(default="", max_length=64)
    exclusive: bool = False
    starts_at: str | None = None
    ends_at: str | None = None
    priority: int = Field(default=100, ge=0)
    active: bool = True


def _promo_snapshot(rule: ShopPromoRule) -> dict:
    return {
        "id": rule.id, "tenant_id": rule.tenant_id, "name": rule.name,
        "kind": rule.kind, "payload": dict(rule.payload or {}),
        "stack_group": rule.stack_group, "exclusive": bool(rule.exclusive),
        "starts_at": rule.starts_at.isoformat() if rule.starts_at else None,
        "ends_at": rule.ends_at.isoformat() if rule.ends_at else None,
        "priority": rule.priority, "active": bool(rule.active),
        "version": int(getattr(rule, "version", 1) or 1),
        "created_at": rule.created_at.isoformat(),
    }


def _parse_promo_time(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(
            tzinfo=None)
    except ValueError as exc:
        raise HTTPException(422, "datetime must be ISO format") from exc


@router.post("/order-nos", dependencies=[Depends(verify_internal)])
async def order_nos(req: OrderIdsIn, db=Depends(get_db)):
    ids = [item for item in dict.fromkeys(req.order_ids) if item]
    rows = (await db.execute(
        select(Order.id, Order.order_no).where(Order.id.in_(ids))
    )).all()
    return {"order_nos": {order_id: order_no for order_id, order_no in rows}}


def _zone_snapshot(zone: ShippingZone) -> dict:
    return {
        "id": zone.id, "tenant_id": zone.tenant_id, "name": zone.name,
        "countries": list(zone.countries or []),
        "currency": zone.currency or "USD",
        "warehouse": zone.warehouse or "",
    }


def _tax_rule_snapshot(rule: TaxRule) -> dict:
    return {
        "id": rule.id, "tenant_id": rule.tenant_id,
        "country": rule.country or "", "kind": rule.kind or "",
        "rate_bps": int(rule.rate_bps or 0),
        "duty_rate_bps": int(rule.duty_rate_bps or 0),
        "de_minimis_cents": int(rule.de_minimis_cents or 0),
        "de_minimis_waives_tax": bool(rule.de_minimis_waives_tax),
        "incoterm": rule.incoterm or "DDP",
        "price_includes_tax": bool(rule.price_includes_tax),
        "shipping_taxable": bool(rule.shipping_taxable),
        "tax_id": rule.tax_id or "", "active": bool(rule.active),
    }


@router.get("/market-zone", dependencies=[Depends(verify_internal)])
async def market_zone(tenant_id: str = Query(...),
                      product_zone_id: str = Query(""),
                      country: str = Query(""),
                      zone_id: str = Query(""), db=Depends(get_db)):
    """Resolve a storefront market to an Order-owned shipping-zone DTO."""
    if zone_id:
        zone = await db.scalar(select(ShippingZone).where(
            ShippingZone.id == zone_id,
            ShippingZone.tenant_id == tenant_id))
        return {"zone": _zone_snapshot(zone) if zone else None}
    country_code = country.strip().upper()
    if not country_code:
        return {"zone": None}
    stmt = select(ShippingZone).where(ShippingZone.tenant_id == tenant_id)
    if product_zone_id:
        stmt = stmt.where(ShippingZone.id == product_zone_id)
    zones = (await db.scalars(stmt)).all()
    zone = next((row for row in zones if country_code in {
        str(code).upper() for code in (row.countries or [])}), None)
    return {"zone": _zone_snapshot(zone) if zone else None}


@router.get("/tax-rule", dependencies=[Depends(verify_internal)])
async def tax_rule(tenant_id: str = Query(...), country: str = Query(""),
                   db=Depends(get_db)):
    """Return the active exact-country rule, then the tenant fallback rule."""
    country_code = country.strip().upper()
    rows = (await db.scalars(select(TaxRule).where(
        TaxRule.tenant_id == tenant_id,
        TaxRule.active.is_(True),
        TaxRule.country.in_([country_code, ""]),
    ))).all()
    rule = next((row for row in rows
                 if (row.country or "").upper() == country_code), None)
    if rule is None:
        rule = next((row for row in rows if not row.country), None)
    return {"rule": _tax_rule_snapshot(rule) if rule else None}


@router.get("/merchant-orders", dependencies=[Depends(verify_internal)])
async def merchant_orders(
        tenant_id: str = Query(..., min_length=1, max_length=36),
        status: str = Query("", max_length=32),
        limit: int = Query(100, ge=1, le=100),
        offset: int = Query(0, ge=0, le=1_000_000),
        db=Depends(get_db)):
    """Bounded seller-tenant page for the Merchant Open API.

    This endpoint is separate from the legacy ERP operations facade so the
    public read contract can evolve without coupling to order-operation code.
    Ownership is applied in Order SQL, before pagination and before DTO
    serialization; a caller cannot supply a second tenant selector.
    """
    stmt = select(Order).where(_merchant_order_filter(tenant_id))
    if status:
        stmt = stmt.where(Order.status == status)
    total = int(await db.scalar(
        select(func.count()).select_from(stmt.subquery())) or 0)
    rows = (await db.scalars(
        stmt.order_by(Order.updated_at.desc(), Order.id)
        .offset(offset).limit(limit))).all()
    return {
        "orders": [_merchant_order_snapshot(row) for row in rows],
        "offset": offset,
        "limit": limit,
        "total": total,
        "has_more": offset + len(rows) < total,
    }


@router.get("/delivered-items/{user_id}",
            dependencies=[Depends(verify_internal)])
async def delivered_items(user_id: str, db=Depends(get_db)):
    rows = (await db.execute(
        select(OrderItem, Order.order_no)
        .join(Order, Order.id == OrderItem.order_id)
        .where(Order.user_id == user_id, Order.status == "delivered")
        .order_by(Order.created_at.desc(), OrderItem.id)
    )).all()
    return {"items": [{
        "order_item_id": item.id, "order_id": item.order_id,
        "order_no": order_no, "product_id": item.product_id,
        "variant_id": item.variant_id or "",
        "variant_sku": item.variant_sku or "",
        "variant_label": item.variant_label or "",
        "product_name": item.product_name, "qty": item.qty,
    } for item, order_no in rows]}


@router.get("/review-item/{order_item_id}",
            dependencies=[Depends(verify_internal)])
async def review_item(order_item_id: str, user_id: str = Query(...),
                      db=Depends(get_db)):
    row = (await db.execute(
        select(OrderItem, Order)
        .join(Order, Order.id == OrderItem.order_id)
        .where(OrderItem.id == order_item_id, Order.user_id == user_id)
    )).first()
    if not row:
        raise HTTPException(404, "order item not found")
    item, order = row
    return {
        "order_item_id": item.id, "order_id": item.order_id,
        "order_no": order.order_no, "product_id": item.product_id,
        "variant_id": item.variant_id or "",
        "variant_sku": item.variant_sku or "",
        "variant_label": item.variant_label or "",
        "product_name": item.product_name, "qty": item.qty,
        "delivered": order.status == "delivered",
        "paid": _order_has_payment_fact(order),
        "verified_purchase": _order_has_payment_fact(order),
        "seller_tenant_id": order.seller_tenant_id,
    }


@router.get("/{order_id}/brief", dependencies=[Depends(verify_internal)])
async def order_brief(order_id: str,
                      tenant_id: str = Query(""),
                      user_id: str = Query(""),
                      db=Depends(get_db)):
    """订单概要；带 tenant_id+user_id 时附加归属校验（挂单场景）。"""
    stmt = select(Order).where(Order.id == order_id)
    if tenant_id or user_id:
        stmt = stmt.where(
            Order.tenant_id == tenant_id,
            Order.user_id == user_id,
        )
    order = await db.scalar(stmt)
    if not order:
        raise HTTPException(404, "order not found")
    return _order_brief_snapshot(order)


@router.post("/verify-guest", dependencies=[Depends(verify_internal)])
async def verify_guest(req: GuestVerifyIn, db=Depends(get_db)):
    order = await db.scalar(select(Order).where(
        Order.order_no == req.order_no.strip()))
    stored = order.guest_token_hash if order else ""
    digest = hashlib.sha256(req.token.strip().encode()).hexdigest()
    if not order or not stored or not secrets.compare_digest(stored, digest):
        raise HTTPException(404, "order not found")
    return _order_brief_snapshot(order)


@router.get("/promo-rules", dependencies=[Depends(verify_internal)])
async def promo_rules(tenant_id: str = Query(..., min_length=1, max_length=36),
                      db=Depends(get_db)):
    rows = (await db.scalars(select(ShopPromoRule).where(
        ShopPromoRule.tenant_id == tenant_id).order_by(
            ShopPromoRule.priority, ShopPromoRule.created_at.desc())
    )).all()
    return {"rules": [_promo_snapshot(row) for row in rows]}


@router.post("/promo-rules", dependencies=[Depends(verify_internal)])
async def create_promo_rule(req: PromoRuleIn, db=Depends(get_db)):
    from MAPstore.services.shop_order.promo_engine import create_promo_rule as create
    rule = await create(
        db, tenant_id=req.tenant_id, name=req.name, kind=req.kind,
        payload=req.payload, stack_group=req.stack_group,
        exclusive=req.exclusive, starts_at=_parse_promo_time(req.starts_at),
        ends_at=_parse_promo_time(req.ends_at), priority=req.priority,
        active=req.active)
    await db.commit()
    return _promo_snapshot(rule)


@router.put("/promo-rules/{rule_id}", dependencies=[Depends(verify_internal)])
async def update_promo_rule(rule_id: str, req: PromoRuleUpdateIn,
                            db=Depends(get_db)):
    row = await db.scalar(select(ShopPromoRule).where(
        ShopPromoRule.id == rule_id,
        ShopPromoRule.tenant_id == req.tenant_id).with_for_update())
    if row is None:
        raise HTTPException(404, "promo rule not found")
    current = int(getattr(row, "version", 1) or 1)
    if current != req.expected_version:
        raise HTTPException(409, detail={
            "code": "promo_activity_version_conflict",
            "expected_version": req.expected_version,
            "current_version": current,
        })
    row.name = req.name.strip()
    row.kind = req.kind.strip()
    row.payload = dict(req.payload or {})
    row.stack_group = req.stack_group
    row.exclusive = req.exclusive
    row.starts_at = _parse_promo_time(req.starts_at)
    row.ends_at = _parse_promo_time(req.ends_at)
    row.priority = req.priority
    row.active = req.active
    row.version = current + 1
    await db.commit()
    return _promo_snapshot(row)


@router.patch("/promo-rules/{rule_id}/active",
              dependencies=[Depends(verify_internal)])
async def set_promo_active(rule_id: str, req: PromoActiveIn, db=Depends(get_db)):
    from MAPstore.services.shop_order.promo_engine import set_promo_active as set_active
    rule = await set_active(db, rule_id=rule_id, tenant_id=req.tenant_id,
                            active=req.active)
    if rule is None:
        raise HTTPException(404, "promo rule not found")
    await db.commit()
    return _promo_snapshot(rule)
