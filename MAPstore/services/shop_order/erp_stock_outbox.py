"""Reliable ORDER-owned delivery of inventory adjustments to shop-erp."""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from datetime import datetime, timedelta

from sqlalchemy import select, update

from MAPstore.core.database import session_for
from MAPstore.core.db_bindings import ORDER
from MAPstore.backend.domain.order_models import OrderErpStockOutbox

log = logging.getLogger("shop_order.erp_stock_outbox")
MAX_ATTEMPTS = 20


async def enqueue_stock_adjustments(db, *, tenant_id: str, order_id: str,
                                    lines: list[dict], rollback: bool,
                                    reason: str, operation_key: str) -> int:
    """Record ERP handoff intent in the current ORDER transaction."""
    mtype = "restock" if rollback else "order"
    merged: dict[tuple[str, str], int] = {}
    for line in lines:
        pid = str(line.get("product_id") or "")
        vid = str(line.get("variant_id") or "")
        qty = int(line.get("qty") or 0)
        if pid and qty > 0:
            merged[(pid, vid)] = merged.get((pid, vid), 0) + qty
    if not merged:
        return 0
    written = 0
    for (pid, vid), qty in merged.items():
        # SQLite and PostgreSQL both support this conflict target.  The
        # fallback query keeps unusual test dialects deterministic.
        existing = await db.scalar(select(OrderErpStockOutbox.id).where(
            OrderErpStockOutbox.tenant_id == tenant_id,
            OrderErpStockOutbox.order_id == order_id,
            OrderErpStockOutbox.operation_key == operation_key,
            OrderErpStockOutbox.product_id == pid,
            OrderErpStockOutbox.variant_id == vid,
            OrderErpStockOutbox.mtype == mtype))
        if existing:
            continue
        db.add(OrderErpStockOutbox(
            tenant_id=tenant_id, order_id=order_id, operation_key=operation_key,
            product_id=pid,
            variant_id=vid, qty=qty, mtype=mtype, reason=reason,
        ))
        written += 1
    return written


async def dispatch_pending_stock_adjustments(*, limit: int = 50, db=None) -> int:
    """Deliver committed rows and retain failures for retry.

    The RPC itself is idempotent by ``order_id + line + mtype``.  Marking rows
    ``processing`` before the network call means a crash leaves a visible,
    retryable record rather than an invisible lost side effect.
    """
    if db is None:
        async with session_for(ORDER) as owned:
            return await dispatch_pending_stock_adjustments(limit=limit, db=owned)
    now = datetime.utcnow()
    # A worker can die after claiming rows.  Reclaim leases from the previous
    # process so they do not remain permanently ``processing``.
    stale = now - timedelta(minutes=5)
    await db.execute(update(OrderErpStockOutbox).where(
        OrderErpStockOutbox.status == "processing",
        OrderErpStockOutbox.updated_at < stale,
    ).values(status="failed", available_at=now,
             last_error="stale processing lease recovered"))
    await db.commit()
    rows = (await db.scalars(select(OrderErpStockOutbox).where(
        OrderErpStockOutbox.status.in_(("pending", "failed")),
        OrderErpStockOutbox.available_at <= now,
        OrderErpStockOutbox.attempts < MAX_ATTEMPTS)
        .with_for_update(skip_locked=True)
        .order_by(OrderErpStockOutbox.created_at).limit(limit))).all()
    if not rows:
        return 0
    for row in rows:
        row.status = "processing"
        row.attempts = int(row.attempts or 0) + 1
    await db.commit()

    from MAPstore.runtime.erp_inventory_client import erp_inventory_client
    groups = defaultdict(list)
    for row in rows:
        groups[(row.tenant_id, row.order_id, row.operation_key,
                row.mtype, row.reason)].append(row)
    delivered = 0
    for (tenant_id, order_id, operation_key, mtype, reason), group in groups.items():
        try:
            await erp_inventory_client.adjust_order_stock(
                tenant_id=tenant_id, order_id=order_id,
                lines=[{"product_id": row.product_id,
                        "variant_id": row.variant_id, "qty": row.qty}
                       for row in group],
                rollback=mtype == "restock", reason=reason,
                operation_key=operation_key)
        except Exception as exc:  # noqa: BLE001 — retain durable retry state
            for row in group:
                row.status = "failed" if row.attempts < MAX_ATTEMPTS else "dead"
                row.last_error = str(exc)[:2000]
                row.available_at = datetime.utcnow() + timedelta(
                    seconds=min(300, 2 ** min(int(row.attempts), 8)))
                row.updated_at = datetime.utcnow()
            log.exception("ERP stock delivery failed id=%s attempt=%s",
                          group[0].id, group[0].attempts)
        else:
            for row in group:
                row.status = "sent"
                row.last_error = ""
                row.updated_at = datetime.utcnow()
                delivered += 1
    await db.commit()
    return delivered


async def stock_outbox_loop(interval: float = 2.0) -> None:
    while True:
        try:
            await dispatch_pending_stock_adjustments()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 — next tick retries
            log.exception("order ERP stock outbox loop failed")
        await asyncio.sleep(interval)
