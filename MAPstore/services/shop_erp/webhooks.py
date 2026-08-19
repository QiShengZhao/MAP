"""批次 D · D4 Webhook 订阅、签名、重试与死信。

复用既有 outbox 可靠发布（events.enqueue_event）做上游，不另造消息系统。
本模块负责下游投递：订阅 CRUD、HMAC-SHA256 签名、指数退避重试、死信终态。
"""
import hashlib
import hmac
import asyncio
import logging
from datetime import datetime, timedelta

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import AuthContext, get_auth, require_role
from MAPstore.backend.domain.d4_openapi_models import (WebhookDelivery,
                                          WebhookSubscription)
from app.infra.db import get_db_for
from app.infra.db_bindings import CATALOG
from app.security.secret_box import (SecretBox, SecretBoxError,
                                     require_secret_box)
from MAPstore.services.shop_erp.audit import record_audit


router = APIRouter(prefix="/v1/erp/webhooks", tags=["shop-erp-webhooks"])
get_db_erp = get_db_for(CATALOG)
_erp_admin = require_role("owner", "admin")

MAX_ATTEMPTS = 5
SIGNATURE_HEADER = "X-Map-Signature"
EVENT_ID_HEADER = "X-Map-Event-Id"
log = logging.getLogger("shop_erp.webhooks")


class SubscriptionIn(BaseModel):
    url: str = Field(min_length=1, max_length=512)
    events: list[str] = Field(default_factory=list)
    secret: str = Field(default="", max_length=256)


class SubscriptionUpdateIn(BaseModel):
    enabled: bool | None = None
    events: list[str] | None = None
    secret: str | None = None


# ------------------------------------------------------------- 签名（纯函数）

def sign_payload(secret: str, body: bytes) -> str:
    """HMAC-SHA256 十六进制签名；无 secret 时返回空串。"""
    if not secret:
        return ""
    return hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def verify_signature(secret: str, body: bytes, signature: str) -> bool:
    if not secret and not signature:
        return True
    if not secret or not signature:
        return False
    return hmac.compare_digest(sign_payload(secret, body), signature)


def _encrypt_secret(secret: str) -> str:
    if not secret:
        return ""
    box = require_secret_box()   # 主密钥缺失 = 拒绝存储，不落明文
    return box.encrypt(secret)


def _decrypt_secret(subscription: WebhookSubscription) -> str:
    if not subscription.secret_ciphertext:
        return ""
    box: SecretBox = require_secret_box()
    return box.decrypt(subscription.secret_ciphertext)


def _next_retry(attempts: int) -> datetime:
    return datetime.utcnow() + timedelta(seconds=min(2 ** attempts, 300))


async def dispatch_outbox_webhooks(db, *, limit: int = 100) -> int:
    """投递已发布 outbox 事件到匹配的商户订阅。"""
    from MAPstore.backend.domain.erp_models import ErpOutboxEvent

    events = (await db.scalars(select(ErpOutboxEvent).where(
        ErpOutboxEvent.status == "published")
        .order_by(ErpOutboxEvent.created_at).limit(limit))).all()
    delivered = 0
    for event in events:
        subscriptions = (await db.scalars(select(WebhookSubscription).where(
            WebhookSubscription.tenant_id == event.tenant_id,
            WebhookSubscription.enabled.is_(True)))).all()
        for subscription in subscriptions:
            events_filter = set(subscription.events or [])
            if events_filter and event.event_type not in events_filter:
                continue
            await deliver_webhook(
                db, subscription=subscription, event_type=event.event_type,
                event_id=f"{event.id}:{subscription.id}",
                payload=event.payload or {})
            delivered += 1
    if delivered:
        await db.commit()
    return delivered


async def webhook_dispatch_loop(interval: float = 15.0) -> None:
    """后台轮询 outbox；投递失败不终止后续轮询。"""
    from app.infra.db import session_for
    from app.infra.db_bindings import CATALOG

    while True:
        try:
            async with session_for(CATALOG) as db:
                await dispatch_outbox_webhooks(db)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            log.exception("webhook dispatcher iteration failed")
        await asyncio.sleep(interval)


def _public(subscription: WebhookSubscription) -> dict:
    return {
        "id": subscription.id,
        "url": subscription.url,
        "events": subscription.events,
        "enabled": subscription.enabled,
        "created_at": subscription.created_at.isoformat(),
        "updated_at": subscription.updated_at.isoformat(),
    }


async def create_subscription(db, *, tenant_id: str, url: str,
                              events: list[str], secret: str = "",
                              ) -> WebhookSubscription:
    row = WebhookSubscription(
        tenant_id=tenant_id, url=url, events=events,
        secret_ciphertext=_encrypt_secret(secret))
    db.add(row)
    await db.flush()
    return row


async def deliver_webhook(db, *, subscription: WebhookSubscription,
                          event_type: str, event_id: str, payload: dict,
                          client: httpx.AsyncClient | None = None) -> str:
    """投递一次并记录结果；返回新状态（success / failed / dead）。

    幂等：同一 ``event_id`` 已成功则不再投递。重试由调用方按
    ``next_retry_at`` 重新调度，本函数只负责单次投递与状态推进。
    """
    existing = await db.scalar(select(WebhookDelivery).where(
        WebhookDelivery.tenant_id == subscription.tenant_id,
        WebhookDelivery.event_id == event_id))
    if existing is not None and existing.status == "success":
        return "success"
    delivery = existing or WebhookDelivery(
        tenant_id=subscription.tenant_id,
        subscription_id=subscription.id, event_type=event_type,
        event_id=event_id, payload=payload)

    body = (f"{event_type}:{event_id}:"
            f"{hashlib.sha256(str(payload).encode()).hexdigest()}").encode()
    signature = sign_payload(_decrypt_secret(subscription), body)
    headers = {SIGNATURE_HEADER: signature, EVENT_ID_HEADER: event_id,
               "Content-Type": "application/json"}
    owns_client = client is None
    if owns_client:
        client = httpx.AsyncClient(timeout=10)
    try:
        resp = await client.post(subscription.url, json=payload, headers=headers)
        ok = resp.status_code < 300
        error = "" if ok else f"HTTP {resp.status_code}"
    except httpx.HTTPError as exc:
        ok = False
        error = f"{type(exc).__name__}: {exc}"
    finally:
        if owns_client:
            await client.aclose()

    delivery.attempts = int(delivery.attempts or 0) + 1
    if ok:
        delivery.status = "success"
        delivery.last_error = ""
        delivery.next_retry_at = None
    elif delivery.attempts >= MAX_ATTEMPTS:
        delivery.status = "dead"
        delivery.last_error = error
        delivery.next_retry_at = None
    else:
        delivery.status = "failed"
        delivery.last_error = error
        delivery.next_retry_at = _next_retry(delivery.attempts)
    if existing is None:
        db.add(delivery)
    await db.flush()
    return delivery.status


@router.get("")
async def list_subscriptions(auth: AuthContext = Depends(get_auth),
                             db=Depends(get_db_erp)):
    rows = (await db.scalars(select(WebhookSubscription).where(
        WebhookSubscription.tenant_id == auth.tenant_id)
        .order_by(WebhookSubscription.created_at.desc()).limit(200))).all()
    return {"subscriptions": [_public(r) for r in rows]}


@router.post("")
async def create_subscription_api(req: SubscriptionIn,
                                  auth: AuthContext = Depends(_erp_admin),
                                  db=Depends(get_db_erp)):
    try:
        row = await create_subscription(
            db, tenant_id=auth.tenant_id, url=req.url.strip(),
            events=req.events, secret=req.secret)
    except SecretBoxError as exc:
        raise HTTPException(503, str(exc)) from exc
    record_audit(db, auth, action="webhook_subscription.created",
                 entity_type="webhook_subscriptions", entity_id=row.id,
                 after=_public(row))
    await db.commit()
    return _public(row)


@router.patch("/{subscription_id}")
async def update_subscription_api(subscription_id: str,
                                  req: SubscriptionUpdateIn,
                                  auth: AuthContext = Depends(_erp_admin),
                                  db=Depends(get_db_erp)):
    row = await db.scalar(select(WebhookSubscription).where(
        WebhookSubscription.id == subscription_id,
        WebhookSubscription.tenant_id == auth.tenant_id))
    if row is None:
        raise HTTPException(404, "subscription not found")
    before = _public(row)
    if req.enabled is not None:
        row.enabled = req.enabled
    if req.events is not None:
        row.events = req.events
    if req.secret is not None:
        try:
            row.secret_ciphertext = _encrypt_secret(req.secret)
        except SecretBoxError as exc:
            raise HTTPException(503, str(exc)) from exc
    record_audit(db, auth, action="webhook_subscription.updated",
                 entity_type="webhook_subscriptions", entity_id=row.id,
                 before=before, after=_public(row))
    await db.commit()
    return _public(row)


@router.delete("/{subscription_id}")
async def delete_subscription_api(subscription_id: str,
                                  auth: AuthContext = Depends(_erp_admin),
                                  db=Depends(get_db_erp)):
    row = await db.scalar(select(WebhookSubscription).where(
        WebhookSubscription.id == subscription_id,
        WebhookSubscription.tenant_id == auth.tenant_id))
    if row is None:
        raise HTTPException(404, "subscription not found")
    await db.delete(row)
    record_audit(db, auth, action="webhook_subscription.deleted",
                 entity_type="webhook_subscriptions", entity_id=subscription_id)
    await db.commit()
    return {"ok": True}


@router.get("/deliveries")
async def list_deliveries(auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db_erp)):
    rows = (await db.scalars(select(WebhookDelivery).where(
        WebhookDelivery.tenant_id == auth.tenant_id)
        .order_by(WebhookDelivery.created_at.desc()).limit(500))).all()
    return {"deliveries": [{
        "id": r.id, "subscription_id": r.subscription_id,
        "event_type": r.event_type, "event_id": r.event_id,
        "status": r.status, "attempts": r.attempts,
        "last_error": r.last_error,
        "next_retry_at": r.next_retry_at.isoformat()
        if r.next_retry_at else None,
        "created_at": r.created_at.isoformat(),
    } for r in rows]}


@router.post("/deliveries/{delivery_id}/retry")
async def retry_delivery(delivery_id: str,
                         auth: AuthContext = Depends(_erp_admin),
                         db=Depends(get_db_erp)):
    row = await db.scalar(select(WebhookDelivery).where(
        WebhookDelivery.id == delivery_id,
        WebhookDelivery.tenant_id == auth.tenant_id))
    if row is None:
        raise HTTPException(404, "delivery not found")
    old_status = row.status
    old_attempts = row.attempts
    row.status = "pending"
    row.attempts = 0
    row.next_retry_at = None
    record_audit(db, auth, action="webhook_delivery.retried",
                 entity_type="webhook_deliveries", entity_id=row.id,
                 before={"status": old_status, "attempts": old_attempts},
                 after={"status": "pending", "attempts": 0})
    await db.commit()
    return {"ok": True, "status": row.status}
