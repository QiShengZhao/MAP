import base64
import logging

import stripe
from fastapi import APIRouter, Depends, Request, HTTPException, Response
from pydantic import BaseModel
from sqlalchemy import select
from app.config import settings
from app.infra import db as db_mod
from app.infra.db import get_db
from app.api.deps import get_auth, require_admin
from app.domain.models import User, BillingAccount
from app.platform_services.billing import BillingService

router = APIRouter(prefix="/v1/billing", tags=["billing"])
log = logging.getLogger(__name__)


def _pem(raw: str) -> bytes:
    """兼容 .env 中将换行写成 \\n 的 PEM 内容。"""
    return raw.replace("\\n", "\n").strip().encode()


def _waffo_verify(payload: bytes, signature: str) -> bool:
    """用 Waffo 公钥做 SHA256withRSA 验签（原始请求体，不得重新序列化）。"""
    if not settings.WAFFO_PUBLIC_KEY or not signature:
        return False
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        key = serialization.load_pem_public_key(_pem(settings.WAFFO_PUBLIC_KEY))
        key.verify(base64.b64decode(signature), payload,
                   padding.PKCS1v15(), hashes.SHA256())
        return True
    except Exception:
        log.exception("waffo webhook signature verification failed")
        return False


def _waffo_sign(body: str) -> str | None:
    """用商户私钥签响应体（Waffo 要求响应必带 X-SIGNATURE）。"""
    if not settings.WAFFO_MERCHANT_PRIVATE_KEY:
        return None
    try:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        key = serialization.load_pem_private_key(
            _pem(settings.WAFFO_MERCHANT_PRIVATE_KEY), password=None)
        sig = key.sign(body.encode(), padding.PKCS1v15(), hashes.SHA256())
        return base64.b64encode(sig).decode()
    except Exception:
        log.exception("waffo webhook response signing failed")
        return None


@router.post("/waffo-webhook", include_in_schema=False)
async def waffo_webhook(request: Request):
    payload = await request.body()
    signature = request.headers.get("x-signature", "")

    def reply(message: str) -> Response:
        body = '{"message":"%s"}' % message
        headers = {"Content-Type": "application/json"}
        sig = _waffo_sign(body)
        if sig:
            headers["X-SIGNATURE"] = sig
        return Response(content=body, status_code=200, headers=headers)

    if not _waffo_verify(payload, signature):
        return reply("failed")

    try:
        event = {}
        if payload:
            import json as _json
            event = _json.loads(payload)
        etype = event.get("eventType", "")
        result = event.get("result") or {}
        # 幂等处理：仅记录事件关键字段；订阅开通逻辑待 Waffo 收银台接入后对接
        log.info("waffo webhook received: type=%s orderId=%s subscriptionId=%s status=%s",
                 etype, result.get("orderId", ""), result.get("subscriptionId", ""),
                 result.get("status") or result.get("subscriptionStatus", ""))
    except Exception:
        log.exception("waffo webhook payload parse failed")
        return reply("failed")
    return reply("success")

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
