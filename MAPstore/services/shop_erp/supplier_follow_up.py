"""连接感知的供应商跟进任务创建与执行。"""
import asyncio
from datetime import datetime, timedelta
import logging
import re
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select

from MAPstore.backend.domain.erp_models import (ErpChannelConnection, ErpSupplier,
                                   ErpSupplierFollowUpTask)
from MAPstore.core import database as db_mod
from MAPstore.core.db_bindings import ERP
from MAPstore.services.shop_erp.events import enqueue_event
from MAPstore.services.shop_erp.webhooks import (
    _pinned_transport,
    resolve_webhook_addresses,
    validate_webhook_url,
)

log = logging.getLogger("shop_erp.supplier_follow_up")
_SECRET_RE = re.compile(
    r"(?i)((?:access[_-]?token|api[_-]?key|client[_-]?secret|password|secret|token)=)[^&\s,}]+"
)


def _safe_error(exc: Exception | str, max_length: int = 200) -> str:
    return _SECRET_RE.sub(r"\1[REDACTED]", str(exc))[:max_length]


async def ensure_follow_up_task(db, *, tenant_id: str, run_id: str,
                                purchase_order_id: str, supplier_id: str,
                                request_json: dict):
    """幂等创建跟进任务，不把未配置连接伪装成已发送。"""
    existing = await db.scalar(select(ErpSupplierFollowUpTask).where(
        ErpSupplierFollowUpTask.tenant_id == tenant_id,
        ErpSupplierFollowUpTask.run_id == run_id))
    if existing:
        return existing
    provider = "manual"
    status = "awaiting_connector"
    if supplier_id:
        supplier = await db.scalar(select(ErpSupplier).where(
            ErpSupplier.tenant_id == tenant_id,
            ErpSupplier.id == supplier_id))
        provider = (supplier.source_channel if supplier and
                    supplier.source_channel else "manual")
        connection = await db.scalar(select(ErpChannelConnection).where(
            ErpChannelConnection.tenant_id == tenant_id,
            ErpChannelConnection.channel == provider,
            # A supplier callback can be configured independently of a sales
            # channel's catalog/order sync verification.  It is still sent
            # only through a persisted, validated callback URL.
            ErpChannelConnection.status.in_(("connected", "configured"))))
        if connection:
            status = "queued"
    task = ErpSupplierFollowUpTask(
        tenant_id=tenant_id, run_id=run_id,
        purchase_order_id=purchase_order_id, supplier_id=supplier_id,
        provider=provider, status=status, request_json=request_json)
    db.add(task)
    await db.flush()
    return task


async def send_follow_up(task, connection) -> dict:
    """通过连接器 webhook 发送跟进请求，不在任务表保存密钥。"""
    url = (connection.config_json or {}).get("follow_up_url")
    if not url:
        raise RuntimeError("supplier connection has no follow_up_url")
    # Follow-up endpoints are tenant-controlled and therefore an SSRF sink.
    # Validate on every delivery, resolve all addresses, and reject redirects;
    # the URL is never allowed to silently switch to a private target.
    url = validate_webhook_url(url)
    addresses = await resolve_webhook_addresses(url)
    async with httpx.AsyncClient(
            timeout=10, follow_redirects=False, trust_env=False,
            transport=_pinned_transport(
                addresses, allow_loopback=(urlsplit(url).scheme == "http"))) as client:
        response = await client.post(url, json=task.request_json)
        response.raise_for_status()
    return {"accepted": True, "provider": connection.channel,
            "status_code": response.status_code}


async def process_follow_up_tasks(db, *, limit: int = 50, sender=None) -> int:
    """发送已配置供应商回调任务，失败按退避重试，成功只发送一次。"""
    now = datetime.utcnow()
    tasks = (await db.scalars(select(ErpSupplierFollowUpTask).where(
        ErpSupplierFollowUpTask.status == "queued",
        ErpSupplierFollowUpTask.available_at <= now,
        ErpSupplierFollowUpTask.attempts < ErpSupplierFollowUpTask.max_attempts)
        .with_for_update(skip_locked=True)
        .order_by(ErpSupplierFollowUpTask.created_at).limit(limit))).all()
    processed = 0
    for task in tasks:
        connection = await db.scalar(select(ErpChannelConnection).where(
            ErpChannelConnection.tenant_id == task.tenant_id,
            ErpChannelConnection.channel == task.provider,
            ErpChannelConnection.status.in_(("connected", "configured"))))
        if not connection:
            task.status = "awaiting_connector"
            task.last_error = "supplier channel connection is not ready"
            processed += 1
            continue
        task.status = "processing"
        task.attempts += 1
        try:
            result = await (sender(task, connection) if sender else
                            send_follow_up(task, connection))
            task.status = "succeeded"
            task.result_json = result
            task.last_error = ""
            await enqueue_event(
                db, tenant_id=task.tenant_id,
                event_type="purchase.delivery_follow_up.sent",
                idempotency_key=f"purchase-follow-up:{task.id}:sent",
                aggregate_type="purchase_order",
                aggregate_id=task.purchase_order_id,
                payload={"task_id": task.id, "run_id": task.run_id,
                         "po_id": task.purchase_order_id,
                         "provider": task.provider, "result": result})
        except Exception as exc:  # noqa: BLE001
            task.status = ("failed" if task.attempts >= task.max_attempts
                           else "queued")
            task.available_at = now + timedelta(
                seconds=min(3600, 2 ** min(task.attempts, 10)))
            task.last_error = _safe_error(exc, 2000)
        processed += 1
    await db.commit()
    return processed


async def follow_up_loop(interval_seconds: int = 2) -> None:
    while True:
        try:
            async with db_mod.session_for(ERP) as db:
                await process_follow_up_tasks(db)
        except Exception:  # noqa: BLE001
            log.exception("supplier follow-up worker failed")
        await asyncio.sleep(interval_seconds)
