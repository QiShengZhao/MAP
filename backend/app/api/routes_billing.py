import base64
import json
import logging
import time
from collections import OrderedDict
from datetime import datetime, timedelta

import stripe
from fastapi import APIRouter, Depends, Request, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from app.config import settings
from app.infra import db as db_mod
from app.infra.db import get_db
from app.api.deps import get_auth, require_admin
from app.domain.models import User, BillingAccount, ProcessedWebhookEvent
from app.platform_services.billing import BillingService

router = APIRouter(prefix="/v1/billing", tags=["billing"])
log = logging.getLogger(__name__)


async def claim_webhook_event(db, provider: str, event_id: str,
                              event_type: str = "") -> bool:
    """抢占事件处理权：首次返回 True，重复投递返回 False。

    依赖 (provider, event_id) 主键唯一约束，并发重投由数据库裁决。"""
    db.add(ProcessedWebhookEvent(provider=provider, event_id=event_id,
                                 event_type=event_type))
    try:
        await db.commit()
        return True
    except IntegrityError:
        await db.rollback()
        return False

# ==================== Waffo Pancake ====================

def _pem(raw: str) -> bytes:
    """兼容 .env 中将换行写成 \\n 的 PEM 内容。"""
    return raw.replace("\\n", "\n").strip().encode()


def _waffo_verify(payload: bytes, signature_header: str) -> bool:
    """Pancake http 通道验签：X-Waffo-Signature: t=<ms>,v1=<base64>，
    签名输入为 ``{t}.{原始请求体}``（原始体，不得重新序列化）。"""
    if not settings.WAFFO_PUBLIC_KEY or not signature_header:
        return False
    try:
        parts = dict(p.split("=", 1) for p in signature_header.split(",")
                     if "=" in p)
        t, v1 = parts.get("t", "").strip(), parts.get("v1", "").strip()
        if not t or not v1:
            return False
        # 防重放：时间戳容差（默认 5 分钟）
        if abs(int(time.time() * 1000) - int(t)) > settings.WAFFO_WEBHOOK_TOLERANCE_MS:
            log.warning("waffo webhook timestamp out of tolerance: %s", t)
            return False
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        key = serialization.load_pem_public_key(_pem(settings.WAFFO_PUBLIC_KEY))
        key.verify(base64.b64decode(v1), f"{t}.{payload.decode('utf-8')}".encode(),
                   padding.PKCS1v15(), hashes.SHA256())
        return True
    except Exception:
        log.exception("waffo webhook signature verification failed")
        return False


# 事件幂等去重（delivery id）：内存 LRU，处理本身幂等，重启重复投递无副作用
_SEEN_EVENTS: "OrderedDict[str, None]" = OrderedDict()

# 商品 → 平台套餐：专业版→pro，团队版→enterprise 配额档
WAFFO_EVENTS = [
    "order.completed", "subscription.activated",
    "subscription.payment_succeeded", "subscription.canceling",
    "subscription.uncanceled", "subscription.updated",
    "subscription.canceled", "subscription.past_due",
    "refund.succeeded", "refund.failed",
]


def _waffo_plan_for(product_name: str, product_id: str) -> str:
    if product_id and product_id == settings.WAFFO_PRODUCT_TEAM_MONTH:
        return "enterprise"
    name = (product_name or "").lower()
    return "enterprise" if "team" in name else "pro"


async def _handle_waffo_event(db, event: dict) -> None:
    etype = event.get("eventType", "")
    data = event.get("data") or {}
    order_id = data.get("orderId", "")
    # 租户定位：下单时写入的 orderMerchantExternalId / metadata.tenant_id
    tenant_id = (data.get("orderMerchantExternalId")
                 or (data.get("metadata") or {}).get("tenant_id") or "")
    log.info("waffo webhook: type=%s order=%s tenant=%s amount=%s %s",
             etype, order_id, tenant_id, data.get("amount"),
             data.get("currency"))
    if not tenant_id:
        # 非本平台发起的订单（如控制台直接测试），仅记录
        return
    if tenant_id.startswith("SHOP-"):
        # 商城实体订单：下单时 external_order_id 写的是订单号，与租户订阅分流
        if etype == "order.completed":
            from MAPstore.services.shop_order.api import confirm_shop_order
            found = await confirm_shop_order(db, tenant_id, order_id)
            if not found:
                log.warning("waffo shop order not found: %s", tenant_id)
        return
    acc = await BillingService.get_account(db, tenant_id)
    if etype in ("subscription.activated", "subscription.payment_succeeded"):
        plan = _waffo_plan_for(data.get("productName", ""),
                               data.get("productId", ""))
        acc.plan = plan
        acc.status = "active"
        acc.billing_interval = "month"
        acc.waffo_order_id = order_id
        if data.get("productId"):
            acc.waffo_product_id = data["productId"]
        acc.current_period_end = datetime.utcnow() + timedelta(days=31)
        await BillingService._apply_plan_quota(db, tenant_id, plan)
    elif etype == "subscription.canceling":
        acc.status = "canceling"  # 期末生效，保留套餐
    elif etype == "subscription.uncanceled":
        acc.status = "active"
    elif etype == "subscription.canceled":
        acc.plan = "free"
        acc.status = "canceled"
        acc.waffo_order_id = ""
        await BillingService._apply_plan_quota(db, tenant_id, "free")
    elif etype == "subscription.past_due":
        acc.status = "past_due"
        acc.plan = "free"
        await BillingService._apply_plan_quota(db, tenant_id, "free")
    await db.flush()


@router.post("/waffo-webhook", include_in_schema=False)
async def waffo_webhook(request: Request):
    payload = await request.body()
    sig_header = request.headers.get("x-waffo-signature", "")
    if not _waffo_verify(payload, sig_header):
        return Response("Invalid signature", status_code=401)
    import json as _json
    try:
        event = _json.loads(payload) if payload else {}
    except Exception:
        log.exception("waffo webhook payload parse failed")
        return Response("OK", status_code=200)  # 报文损坏不重试
    delivery_id = event.get("id", "")
    if delivery_id:
        if delivery_id in _SEEN_EVENTS:
            return Response("OK", status_code=200)
        _SEEN_EVENTS[delivery_id] = None
        while len(_SEEN_EVENTS) > 2000:
            _SEEN_EVENTS.popitem(last=False)
    try:
        async with db_mod.session_factory() as db:
            await _handle_waffo_event(db, event)
            await db.commit()
    except Exception:
        log.exception("waffo webhook event handling failed")
        # 返回 500 触发平台重试（验签已过，重投会被去重跳过，需先移除标记）
        _SEEN_EVENTS.pop(delivery_id, None)
        return Response("Processing failed", status_code=500)
    return Response("OK", status_code=200)


class WaffoCheckoutReq(BaseModel):
    plan: str = "pro"            # pro | team


@router.post("/waffo/checkout")
async def waffo_checkout(req: WaffoCheckoutReq,
                         auth=Depends(require_admin), db=Depends(get_db)):
    from MAPstore.backend.platform_services.waffo import PancakeClient, WaffoError
    product_id = {"pro": settings.WAFFO_PRODUCT_PRO_MONTH,
                  "team": settings.WAFFO_PRODUCT_TEAM_MONTH}.get(req.plan)
    if not product_id:
        raise HTTPException(400, f"waffo product not configured for plan '{req.plan}'")
    user = await db.get(User, auth.user_id)
    client = PancakeClient()
    try:
        session = await client.create_checkout_session(
            product_id, settings.WAFFO_CURRENCY,
            buyer_email=user.email if user else None,
            success_url=f"{settings.BILLING_PUBLIC_URL}/billing/success",
            metadata={"tenant_id": auth.tenant_id, "plan": req.plan},
            external_order_id=auth.tenant_id)
    except WaffoError as e:
        raise HTTPException(502, str(e))
    acc = await BillingService.get_account(db, auth.tenant_id)
    acc.waffo_product_id = product_id
    await db.commit()
    return {"checkout_url": session.get("checkoutUrl"),
            "session_id": session.get("sessionId"),
            "expires_at": session.get("expiresAt")}


@router.post("/waffo/cancel")
async def waffo_cancel(auth=Depends(require_admin), db=Depends(get_db)):
    from MAPstore.backend.platform_services.waffo import PancakeClient, WaffoError
    acc = await BillingService.get_account(db, auth.tenant_id)
    if not acc.waffo_order_id:
        raise HTTPException(400, "no waffo subscription")
    client = PancakeClient()
    try:
        result = await client.cancel_subscription(acc.waffo_order_id)
    except WaffoError as e:
        raise HTTPException(502, str(e))
    status = result.get("status", "")
    if status:
        acc.status = status
    if status == "canceled":
        acc.plan = "free"
        await BillingService._apply_plan_quota(db, auth.tenant_id, "free")
    await db.commit()
    return {"order_id": result.get("orderId", acc.waffo_order_id),
            "status": status}

@router.get("")
async def billing_status(auth=Depends(get_auth), db=Depends(get_db)):
    acc = await BillingService.get_account(db, auth.tenant_id)
    return {"plan": acc.plan, "status": acc.status,
            "interval": acc.billing_interval,
            "current_period_end": acc.current_period_end.isoformat()
                if acc.current_period_end else None}

class CheckoutReq(BaseModel):
    promo_code: str | None = None
    currency: str | None = None
    interval: str = "month"
    seats: int = 0

@router.post("/checkout")
async def checkout(req: CheckoutReq = CheckoutReq(),
                   auth=Depends(require_admin), db=Depends(get_db)):
    user = await db.get(User, auth.user_id)
    try:
        url = await BillingService.create_checkout(
            db, auth.tenant_id, user.email, promo_code=req.promo_code,
            currency=req.currency, interval=req.interval, seats=req.seats)
    except ValueError as e:
        raise HTTPException(400, str(e))
    await db.commit()
    return {"checkout_url": url}

@router.post("/portal")
async def portal(auth=Depends(require_admin), db=Depends(get_db)):
    acc = await BillingService.get_account(db, auth.tenant_id)
    if not acc.stripe_customer_id:
        raise HTTPException(400, "no billing account")
    return {"portal_url": await BillingService.create_portal(db, auth.tenant_id)}

class IntervalReq(BaseModel):
    interval: str

@router.post("/interval")
async def switch_interval(req: IntervalReq, auth=Depends(require_admin),
                          db=Depends(get_db)):
    try:
        result = await BillingService.switch_interval(db, auth.tenant_id,
                                                      req.interval)
    except ValueError as e:
        raise HTTPException(400, str(e))
    await db.commit()
    return result

@router.get("/seats")
async def seat_status(auth=Depends(get_auth), db=Depends(get_db)):
    from app.platform_services.seats import SeatService
    acc = await BillingService.get_account(db, auth.tenant_id)
    used = await SeatService.member_count(db, auth.tenant_id)
    return {"used": used, "included": settings.SEATS_INCLUDED_IN_BASE,
            "purchased": acc.seats_purchased,
            "capacity": SeatService.seat_capacity(acc),
            "interval": acc.billing_interval}

class SeatsReq(BaseModel):
    seats: int

@router.put("/seats")
async def set_seats(req: SeatsReq, auth=Depends(require_admin),
                    db=Depends(get_db)):
    from app.platform_services.seats import SeatService
    acc = await BillingService.get_account(db, auth.tenant_id)
    if not acc.si_seats:
        raise HTTPException(400, "no active seat subscription")
    used = await SeatService.member_count(db, auth.tenant_id)
    if settings.SEATS_INCLUDED_IN_BASE + req.seats < used:
        raise HTTPException(400, f"cannot reduce below usage ({used} members)")
    stripe.SubscriptionItem.modify(acc.si_seats, quantity=req.seats,
                                   proration_behavior="create_prorations")
    acc.seats_purchased = req.seats
    await db.commit()
    return {"ok": True, "purchased": req.seats}

class CouponReq(BaseModel):
    promo_code: str

@router.post("/coupon")
async def apply_coupon(req: CouponReq, auth=Depends(require_admin),
                       db=Depends(get_db)):
    try:
        return await BillingService.apply_coupon_to_subscription(
            db, auth.tenant_id, req.promo_code)
    except ValueError as e:
        raise HTTPException(400, str(e))

@router.get("/preview")
async def preview(auth=Depends(get_auth), db=Depends(get_db)):
    return await BillingService.preview_invoice(db, auth.tenant_id)

@router.get("/promo/{code}/validate")
async def validate_promo(code: str, auth=Depends(get_auth)):
    found = stripe.PromotionCode.list(code=code, active=True, limit=1)
    if not found.data:
        return {"valid": False}
    c = found.data[0].coupon
    return {"valid": True, "percent_off": c.get("percent_off"),
            "duration": c.get("duration")}

@router.post("/webhook", include_in_schema=False)
async def stripe_webhook(request: Request):
    payload = await request.body()
    sig = request.headers.get("stripe-signature", "")
    try:
        event = stripe.Webhook.construct_event(
            payload, sig, settings.STRIPE_WEBHOOK_SECRET)
    except Exception:
        raise HTTPException(400, "invalid signature")
    obj = event["data"]["object"]
    async with db_mod.session_factory() as db:
        if event["type"] in ("customer.subscription.created",
                             "customer.subscription.updated",
                             "customer.subscription.deleted"):
            await BillingService.sync_subscription(db, obj)
            await db.commit()
        elif event["type"] == "invoice.payment_failed":
            sub_id = obj.get("subscription")
            if sub_id:
                acc = (await db.execute(select(BillingAccount).where(
                    BillingAccount.base_subscription_id == sub_id
                ))).scalar_one_or_none()
                if acc:
                    await BillingService._apply_plan_quota(
                        db, acc.tenant_id, "free")
                    await db.commit()
    return {"received": True}


@router.post("/stripe-shop-webhook", include_in_schema=False)
async def stripe_shop_webhook(request: Request):
    """商城 Stripe 回调：确认收款 / Stripe 侧退款与争议对账。

    与订阅账单的 /webhook 分离：独立验签密钥（STRIPE_SHOP_WEBHOOK_SECRET）。
    事件：checkout.session.completed（确认订单）、charge.refunded（退款对账）、
    charge.dispute.created（争议告警）。"""
    from MAPstore.backend.platform_services.payment import PaymentError, instantiate_provider
    provider = instantiate_provider("stripe")
    payload = await request.body()
    try:
        event = provider.verify_webhook(
            payload, request.headers.get("stripe-signature", ""))
    except PaymentError:
        return Response("Invalid signature", status_code=400)
    if not event:
        return Response("OK", status_code=200)  # 报文损坏不重试
    # B6-1：handler 只消费规范形状，不再直读 Stripe 原生字段——接第二家
    # 收单时这段逻辑原样复用，差异全部消化在各 provider 的 normalizer 里。
    # （mode!=payment 的订阅事件在 normalizer 里归为 kind=""，此处统一忽略）
    norm = provider.normalize_webhook_event(event)
    kind = norm["kind"]

    # 事件级幂等：Stripe 会重投，先落唯一键把重复事件直接短路
    event_id = norm["event_id"]
    if event_id:
        try:
            async with db_mod.session_factory() as db:
                if not await claim_webhook_event(db, "stripe_shop",
                                                 event_id,
                                                 event.get("type", "")):
                    log.info("duplicate stripe shop webhook ignored: %s",
                             event_id)
                    return Response("OK", status_code=200)
        except Exception:
            log.exception("webhook idempotency check failed, processing anyway")

    if kind == "checkout_completed":
        order_no = norm["order_ref"]
        pay_id = norm["payment_ref"]
        log.info("stripe shop webhook: order=%s payment=%s amount=%s",
                 order_no, pay_id, norm["amount_cents"])
        if not order_no.startswith("SHOP-"):
            return Response("OK", status_code=200)
        try:
            async with db_mod.session_factory() as db:
                from MAPstore.services.shop_order.api import confirm_shop_order
                found = await confirm_shop_order(db, order_no, pay_id)
                if not found:
                    log.warning("stripe shop order not found: %s", order_no)
                await db.commit()
        except Exception:
            log.exception("stripe shop webhook handling failed")
            return Response("Processing failed", status_code=500)
        return Response("OK", status_code=200)

    if kind in ("refund", "dispute"):
        pi = norm["payment_ref"]
        try:
            async with db_mod.session_factory() as db:
                if kind == "refund":
                    from MAPstore.services.shop_order.api import reconcile_stripe_refund
                    hit = await reconcile_stripe_refund(
                        db, pi, norm["amount_cents"], norm["total_cents"])
                    if not hit:
                        log.info("charge.refunded not matched to shop order: "
                                 "%s", pi)
                else:
                    from MAPstore.services.shop_order.api import notify_stripe_dispute
                    hit = await notify_stripe_dispute(
                        db, pi, norm["dispute_ref"], norm["reason"])
                    if not hit:
                        log.info("dispute not matched to shop order: %s", pi)
                await db.commit()
        except Exception:
            log.exception("stripe shop webhook handling failed")
            return Response("Processing failed", status_code=500)
        return Response("OK", status_code=200)

    return Response("OK", status_code=200)
