"""order 域内部端点：供 catalog（评价资格）与 support（工单挂单/访客验证）
经 service_client 跨库取数。

仅服务间可调（X-Internal-Token）；/internal/* 不进 Ingress。
"""
import logging
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field
from sqlalchemy import delete, func, select
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.infra.db import get_db_for
from app.infra.db_bindings import ORDER
from app.infra.service_client import OrderClient
from MAPstore.backend.domain.commerce_order_models import (ProcessedWebhookEvent,
                                                           ShopPromoRule,
                                                           Order, OrderItem)

log = logging.getLogger("api.shop.order.internal")
router = APIRouter(prefix="/internal/orders", tags=["internal"])
get_db = get_db_for(ORDER)


def verify_internal(x_internal_token: str = Header(...)):
    if x_internal_token != settings.INTERNAL_TOKEN:
        raise HTTPException(403, "forbidden")


class GuestVerifyIn(BaseModel):
    order_no: str = Field(min_length=1, max_length=64)
    token: str = Field(min_length=1, max_length=128)


class OrderIdsIn(BaseModel):
    order_ids: list[str] = Field(min_length=1, max_length=500)


class WebhookClaimIn(BaseModel):
    provider: str = Field(min_length=1, max_length=32)
    event_id: str = Field(min_length=1, max_length=255)
    event_type: str = Field(default="", max_length=128)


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
    db.add(ProcessedWebhookEvent(provider=req.provider, event_id=req.event_id,
                                 event_type=req.event_type))
    try:
        await db.commit()
        return {"claimed": True}
    except IntegrityError:
        await db.rollback()
        return {"claimed": False}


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
    event_id = norm["event_id"]
    if not event_id:
        # Genuine Stripe Events always have an id.  A signed-but-idless body
        # cannot participate in the database idempotency claim and must not
        # mutate payment state.
        return Response("Missing event id", status_code=400)
    claimed = False
    try:
        claimed_result = await claim_webhook_event(WebhookClaimIn(
            provider="stripe_shop", event_id=event_id,
            event_type=event.get("type", "")), db)
        claimed = bool(claimed_result["claimed"])
        if not claimed:
            return Response("OK")
        kind = norm["kind"]
        if kind == "checkout_completed" and norm["order_ref"].startswith("SHOP-"):
            # The Stripe event carries the authoritative amount/currency paid.
            # Forward both so Order can fail closed before changing status;
            # retain the old call shape for custom/legacy normalizers.
            if "amount_cents" in norm and "currency" in norm:
                confirmed = await confirm_shop_order(
                    db, norm["order_ref"], norm["payment_ref"],
                    amount_cents=norm["amount_cents"],
                    currency=norm["currency"])
            else:
                confirmed = await confirm_shop_order(
                    db, norm["order_ref"], norm["payment_ref"])
            if not confirmed:
                # Do not acknowledge a paid event that could not be reconciled
                # to the persisted order. Releasing the claim in the exception
                # handler makes the event retryable and visible in Stripe's
                # failed-webhook dashboard instead of silently losing money.
                raise RuntimeError(
                    f"Stripe payment did not reconcile: {norm['order_ref']}")
        elif kind == "refund":
            await reconcile_stripe_refund(db, norm["payment_ref"],
                                          norm["amount_cents"],
                                          norm["total_cents"])
        elif kind == "dispute":
            await notify_stripe_dispute(db, norm["payment_ref"],
                                        norm["dispute_ref"], norm["reason"])
    except Exception:
        # Claiming before business handling closes the duplicate window, but a
        # failed handler must remain retryable. Roll back uncommitted order
        # mutations, remove only our claim, then let FastAPI return 500 so
        # Stripe retries the event. Handler functions that already committed
        # remain protected by their own state/amount idempotency.
        if claimed and event_id:
            try:
                await db.rollback()
                await db.execute(delete(ProcessedWebhookEvent).where(
                    ProcessedWebhookEvent.provider == "stripe_shop",
                    ProcessedWebhookEvent.event_id == event_id))
                await db.commit()
            except Exception:  # noqa: BLE001 - preserve the original failure
                log.exception("failed to release Stripe webhook claim %s",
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


def _promo_snapshot(rule: ShopPromoRule) -> dict:
    return {
        "id": rule.id, "tenant_id": rule.tenant_id, "name": rule.name,
        "kind": rule.kind, "payload": dict(rule.payload or {}),
        "stack_group": rule.stack_group, "exclusive": bool(rule.exclusive),
        "starts_at": rule.starts_at.isoformat() if rule.starts_at else None,
        "ends_at": rule.ends_at.isoformat() if rule.ends_at else None,
        "priority": rule.priority, "active": bool(rule.active),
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
    client = OrderClient(force_local=True)
    return {"order_nos": await client.order_nos(req.order_ids, db)}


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
    }


@router.get("/{order_id}/brief", dependencies=[Depends(verify_internal)])
async def order_brief(order_id: str,
                      tenant_id: str = Query(""),
                      user_id: str = Query(""),
                      db=Depends(get_db)):
    """订单概要；带 tenant_id+user_id 时附加归属校验（挂单场景）。"""
    client = OrderClient(force_local=True)
    if tenant_id or user_id:
        brief = await client.order_brief_for_user(
            order_id, tenant_id, user_id, db)
    else:
        brief = await client.order_brief(order_id, db)
    if not brief:
        raise HTTPException(404, "order not found")
    return brief


@router.post("/verify-guest", dependencies=[Depends(verify_internal)])
async def verify_guest(req: GuestVerifyIn, db=Depends(get_db)):
    client = OrderClient(force_local=True)
    brief = await client.verify_guest_order(req.order_no, req.token, db)
    if not brief:
        raise HTTPException(404, "order not found")
    return brief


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
