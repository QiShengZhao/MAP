"""Platform-admin RPCs whose data is owned by Order."""
from __future__ import annotations

from datetime import datetime, timedelta
import re

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import Response
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from MAPstore.core.config import settings
from MAPstore.backend.domain.commerce_order_models import Order, RefundRequest, ShopFunnelEvent
from MAPstore.backend.domain.order_models import OrderErpStockOutbox
from MAPstore.runtime.management_audit import (
    decision_text, get_management_db_for, legacy_audit_feed, management_actor,
    record_management_event,
)
from MAPstore.core.db_bindings import ORDER
from MAPstore.core.database import get_db_for
from MAPstore.contracts import order as order_contract


router = APIRouter(prefix="/internal/platform-admin", tags=["internal-platform-admin"])

_PAYMENT_PROVIDER_RE = re.compile(r"^[a-z][a-z0-9_]{1,15}$")


def _channel_public(row: PaymentChannel) -> dict:
    return {"id": row.id, "provider": row.provider,
            "display_name": row.display_name, "enabled": row.enabled,
            "countries": row.countries or [], "currencies": row.currencies or [],
            "priority": row.priority, "capabilities": row.capabilities or {},
            "secret_masked": row.secret_masked, "key_version": row.key_version,
            "has_secret": bool(row.secret_ciphertext), "last_error": row.last_error,
            "updated_at": row.updated_at.isoformat() if row.updated_at else ""}


def _channel_codes(values: list, width: int) -> list[str]:
    normalized: list[str] = []
    for raw in values or []:
        value = str(raw or "").strip().upper()
        if not value:
            continue
        if len(value) != width:
            raise HTTPException(400, f"expected ISO code of length {width}: {value!r}")
        if value not in normalized:
            normalized.append(value)
    return normalized


def _validate_channel_body(body: dict) -> str:
    provider = str(body.get("provider", ""))
    if not _PAYMENT_PROVIDER_RE.fullmatch(provider):
        raise HTTPException(422, "invalid payment provider identifier")
    priority = int(body.get("priority", 100))
    if priority < 0 or priority > 10_000:
        raise HTTPException(422, "priority must be between 0 and 10000")
    return provider


_SHIPPING_ZONE_INT_FIELDS = (
    "base_fee_cents", "addl_item_fee_cents", "brokerage_fee_cents", "per_kg_fee_cents",
    "free_weight_g", "free_shipping_threshold_cents",
    "free_shipping_max_weight_g", "handling_business_days",
    "transit_min_business_days", "transit_max_business_days",
)


def _shipping_zone_values(body: dict) -> dict:
    """Normalize and validate the admin shipping-zone write contract."""
    values = {k: body[k] for k in (
        "name", "countries", "base_fee_cents", "addl_item_fee_cents",
        "brokerage_fee_cents",
        "per_kg_fee_cents", "free_weight_g", "free_shipping_threshold_cents",
        "free_shipping_max_weight_g", "handling_business_days",
        "transit_min_business_days", "transit_max_business_days",
        "currency", "warehouse") if k in body}
    # ``processing_business_days`` is accepted as an integration alias while
    # the persisted canonical field remains handling_business_days.
    if "handling_business_days" not in values and "processing_business_days" in body:
        values["handling_business_days"] = body["processing_business_days"]
    if "name" in values:
        values["name"] = str(values["name"] or "").strip()
        if not values["name"] or len(values["name"]) > 128:
            raise HTTPException(422, "shipping zone name must be 1-128 characters")
    if "countries" in values:
        if not isinstance(values["countries"], list):
            raise HTTPException(422, "countries must be an array of ISO-2 codes")
        values["countries"] = _channel_codes(values["countries"], 2)
        if not values["countries"]:
            raise HTTPException(422, "shipping zone must contain at least one country")
    if "currency" in values:
        currency = str(values["currency"] or "").strip().upper()
        if len(currency) != 3 or not currency.isalpha():
            raise HTTPException(422, "currency must be an ISO-4217 alpha-3 code")
        values["currency"] = currency
    if "warehouse" in values:
        values["warehouse"] = str(values["warehouse"] or "").strip()
        if len(values["warehouse"]) > 64:
            raise HTTPException(422, "warehouse label must be at most 64 characters")
    for key in _SHIPPING_ZONE_INT_FIELDS:
        if key not in values:
            continue
        value = values[key]
        # Nullable is intentional: it retracts a prior brokerage rule and
        # makes the destination not-quoted again.  Other numeric zone inputs
        # remain non-null and non-negative.
        if key == "brokerage_fee_cents" and value is None:
            continue
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise HTTPException(422, f"{key} must be a non-negative integer")
    minimum = values.get("transit_min_business_days")
    maximum = values.get("transit_max_business_days")
    if minimum is not None and maximum is not None and minimum > maximum:
        raise HTTPException(422, "transit_min_business_days cannot exceed transit_max_business_days")
    return values


def _shipping_zone_public(row) -> dict:
    handling = int(row.handling_business_days or 0)
    transit_min = int(row.transit_min_business_days or 0)
    transit_max = int(row.transit_max_business_days or 0)
    return {
        "id": row.id, "name": row.name, "countries": row.countries or [],
        "base_fee_cents": int(row.base_fee_cents or 0),
        "addl_item_fee_cents": int(row.addl_item_fee_cents or 0),
        "brokerage_fee_cents": (
            int(row.brokerage_fee_cents)
            if row.brokerage_fee_cents is not None else None),
        "per_kg_fee_cents": int(getattr(row, "per_kg_fee_cents", 0) or 0),
        "free_weight_g": int(getattr(row, "free_weight_g", 0) or 0),
        "free_shipping_threshold_cents": int(getattr(row, "free_shipping_threshold_cents", 0) or 0),
        "free_shipping_max_weight_g": int(getattr(row, "free_shipping_max_weight_g", 0) or 0),
        "handling_business_days": handling,
        "processing_business_days": handling,
        "transit_min_business_days": transit_min,
        "transit_max_business_days": transit_max,
        "eta_min_business_days": handling + transit_min,
        "eta_max_business_days": handling + transit_max,
        "service_level": "tracked_standard",
        "currency": row.currency, "warehouse": row.warehouse,
    }


def _store_channel_secret(row: PaymentChannel, secret: str) -> None:
    from MAPstore.core.secret_box import ENVELOPE_VERSION, SecretBoxError, require_secret_box
    try:
        box = require_secret_box()
    except SecretBoxError as exc:
        raise HTTPException(503, str(exc)) from exc
    row.secret_ciphertext = box.encrypt(secret)
    row.secret_masked = box.mask(secret)
    row.key_version = ENVELOPE_VERSION


def verify_internal(request: Request,
                    x_internal_token: str = Header(default="")) -> None:
    from MAPstore.core.service_credentials import require_commerce_service_request
    require_commerce_service_request(request, x_internal_token)


get_db = get_management_db_for(ORDER, verify_internal)


@router.get("/overview", dependencies=[Depends(verify_internal)])
async def order_overview(tenant_id: str = "", by_tenant: int = 0,
                         db=Depends(get_db)):
    paid = list(order_contract.PAID_STATUSES)
    today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    day0 = today - timedelta(days=6)

    funnel_names = ("product_view", "add_to_cart", "begin_checkout",
                    "payment_redirect", "payment_success", "payment_fail")
    funnel = {name: 0 for name in funnel_names}
    funnel_stmt = (select(ShopFunnelEvent.event, func.count())
                   .where(ShopFunnelEvent.created_at >= day0))
    if tenant_id:
        funnel_stmt = funnel_stmt.where(ShopFunnelEvent.tenant_id == tenant_id)
    for name, count in (await db.execute(
            funnel_stmt.group_by(ShopFunnelEvent.event))).all():
        if name in funnel:
            funnel[name] = int(count or 0)

    def scope(*extra):
        clauses = [Order.is_test.is_(False), *extra]
        if tenant_id:
            clauses.append(Order.tenant_id == tenant_id)
        return clauses

    gmv = await db.scalar(select(func.coalesce(func.sum(Order.total_cents), 0))
                          .where(*scope(Order.status.in_(paid))))
    orders_today = await db.scalar(select(func.count()).select_from(Order).where(
        *scope(Order.created_at >= today, Order.status != "cancelled")))
    pending_ship = await db.scalar(select(func.count()).select_from(Order).where(
        *scope(Order.status.in_((order_contract.PAID,
                                order_contract.PARTIALLY_SHIPPED)))))
    refund_stmt = select(func.count()).select_from(RefundRequest).where(
        RefundRequest.status == "pending")
    if tenant_id:
        refund_stmt = refund_stmt.where(RefundRequest.tenant_id == tenant_id)
    open_refunds = await db.scalar(refund_stmt)
    daily: dict = {}
    for created_at, cents in (await db.execute(select(
            Order.created_at, Order.total_cents).where(
                *scope(Order.created_at >= day0, Order.status.in_(paid))))).all():
        key = created_at.date()
        count, total = daily.get(key, (0, 0))
        daily[key] = (count + 1, total + int(cents or 0))
    trend = []
    for offset in range(6, -1, -1):
        day = today - timedelta(days=offset)
        count, total = daily.get(day.date(), (0, 0))
        trend.append({"date": day.strftime("%m-%d"), "orders": count,
                      "gmv_cents": total})
    lifetime_paid = await db.scalar(select(func.count()).select_from(Order)
                                    .where(*scope(Order.status.in_(paid))))
    result = {"gmv_cents": int(gmv or 0),
              "orders_today": int(orders_today or 0),
              "pending_ship": int(pending_ship or 0),
              "open_refunds": int(open_refunds or 0), "trend": trend,
              "funnel": funnel,
              "lifetime_paid": int(lifetime_paid or 0)}
    if by_tenant:
        gmv_rows = dict((await db.execute(select(
            Order.tenant_id, func.coalesce(func.sum(Order.total_cents), 0))
            .where(Order.is_test.is_(False), Order.status.in_(paid))
            .group_by(Order.tenant_id))).all())
        count_rows = dict((await db.execute(select(Order.tenant_id, func.count())
            .where(Order.is_test.is_(False), Order.status.in_(paid))
            .group_by(Order.tenant_id))).all())
        result["by_tenant"] = {tid: {"gmv_cents": int(gmv_rows.get(tid, 0) or 0),
                                    "orders": int(count_rows.get(tid, 0) or 0)}
                               for tid in set(gmv_rows) | set(count_rows)}
    return result


def _admin_tenant(request: Request) -> str:
    return request.query_params.get("tenant_id") or request.headers.get(
        "x-platform-tenant-id", "")


def _admin_list_params(request: Request, *names):
    params = request.query_params
    if any(len(params.getlist(name)) > 1 for name in names):
        raise HTTPException(422, "ambiguous management list filter")
    return params


_ORDER_EMAIL_SEARCH_ACCOUNTS = 64
_ORDER_EXPORT_LIMIT = 5000


async def _platform_order_users(user_ids, users: dict[str, dict]) -> None:
    """Read deduplicated Identity DTOs, never a foreign owner database."""
    from asyncio import gather
    from MAPstore.runtime.commerce_authority_client import commerce_authority_client

    missing = list(dict.fromkeys(uid for uid in user_ids if uid and uid not in users))
    # Keep owner RPC concurrency bounded, including the larger CSV result set.
    # An unavailable owner fails the request; it must not become an empty match.
    for start in range(0, len(missing), 8):
        batch = missing[start:start + 8]
        facts = await gather(*(commerce_authority_client.user_brief(uid) for uid in batch))
        users.update(zip(batch, facts))


async def _platform_order_query(request: Request, db):
    """Shared global manager scope and pre-pagination list/export filters."""
    from sqlalchemy import and_, or_
    from MAPstore.services.shop_order.erp_internal_api import _parse_time, _tenant_order_filter

    management_actor(db)
    params = _admin_list_params(request, "tenant_id", "status", "q", "since", "until")
    # A live manager session authorizes global ORDER-owned reads. The platform
    # shop header is not a merchant selector; only an explicit filter narrows it.
    stmt = select(Order)
    target = params.get("tenant_id", "").strip()
    if target:
        stmt = stmt.where(_tenant_order_filter(target))
    status = params.get("status", "").strip()
    if status:
        stmt = stmt.where(Order.status == status)
    for field, operator in (("since", Order.updated_at.__ge__),
                            ("until", Order.updated_at.__lt__)):
        if params.get(field):
            stmt = stmt.where(operator(_parse_time(params[field], field)))
    users: dict[str, dict] = {}
    query = params.get("q", "").strip()
    if query:
        # Identity has a registered per-user DTO RPC, not a global email search.
        # Match ALL distinct accounts in this owner scope before count/page, or
        # explicitly refuse an oversized search; never return a partial match.
        account_email = and_(Order.user_id != "", Order.guest_email == "")
        candidates = (await db.scalars(stmt.with_only_columns(Order.user_id)
            .where(account_email).distinct().order_by(Order.user_id)
            .limit(_ORDER_EMAIL_SEARCH_ACCOUNTS + 1))).all()
        if len(candidates) > _ORDER_EMAIL_SEARCH_ACCOUNTS:
            raise HTTPException(422, f"buyer email search exceeds {_ORDER_EMAIL_SEARCH_ACCOUNTS} "
                                "accounts; narrow tenant_id, status, since or until")
        await _platform_order_users(candidates, users)
        matches = [uid for uid, facts in users.items()
                   if facts.get("exists") and query.lower() in facts.get("email", "").lower()]
        stmt = stmt.where(or_(
            Order.order_no.icontains(query, autoescape=True),
            Order.guest_email.icontains(query, autoescape=True),
            and_(account_email, Order.user_id.in_(matches))))
    return stmt, users


async def _platform_order_records(db, rows, users: dict[str, dict], *, details: bool = True):
    from collections import defaultdict
    from MAPstore.backend.domain.commerce_order_models import OrderItem, Shipment
    from MAPstore.services.shop_order.erp_internal_api import _order_snapshot, _shipment_snapshot

    management_actor(db)
    await _platform_order_users((row.user_id for row in rows if not row.guest_email), users)
    items, shipments = defaultdict(list), defaultdict(list)
    ids = [row.id for row in rows]
    if details and ids:
        # Child facts must match both the selected order and its actual buyer
        # tenant. A malformed foreign-tenant child cannot leak through the DTO.
        children = (await db.scalars(select(OrderItem).join(
            Order, Order.id == OrderItem.order_id).where(
            Order.id.in_(ids), OrderItem.tenant_id == Order.tenant_id)
            .order_by(OrderItem.id))).all()
        for child in children:
            items[child.order_id].append(child)
        deliveries = (await db.scalars(select(Shipment).join(
            Order, Order.id == Shipment.order_id).where(
            Order.id.in_(ids), Shipment.tenant_id == Order.tenant_id)
            .order_by(Shipment.shipped_at, Shipment.id))).all()
        for delivery in deliveries:
            shipments[delivery.order_id].append(_shipment_snapshot(delivery))
    records = []
    for row in rows:
        item = _order_snapshot(row, items[row.id], shipments[row.id])
        item["buyer_email"] = item["guest_email"] or users.get(row.user_id, {}).get("email", "")
        item["is_guest"] = not bool(row.user_id)
        item["shipment"] = item["shipments"][-1] if item["shipments"] else None
        records.append(item)
    return records


def _payout_webhook_signature(request: Request, provider: str) -> str:
    """Read the provider signature without altering the request body."""
    names = {
        "stripe": "stripe-signature",
        "wise": "x-signature-sha256",
        "paypal": "paypal-transmission-sig",
    }
    return (request.headers.get(names.get(provider, ""), "")
            or request.headers.get("x-webhook-signature", "")
            or request.headers.get("signature", ""))


def _normalize_payout_webhook(event: dict, provider: str) -> dict:
    """Translate a verified provider event to the payout update contract."""
    if not isinstance(event, dict):
        return {}
    # Explicit DTOs are retained for local/sandbox compatibility and for
    # providers whose webhook payload is already normalized.
    if event.get("external_ref"):
        raw_status = str(event.get("status") or "").lower()
        status = {"completed": "paid", "outgoing_payment_sent": "paid",
                  "failed": "failed", "cancelled": "rejected",
                  "canceled": "rejected", "rejected": "rejected"}.get(
                      raw_status, raw_status)
        return {"event_id": str(event.get("event_id") or event.get("id") or ""),
                "external_ref": str(event.get("external_ref") or ""),
                "status": status,
                "note": str(event.get("note") or event.get("failure_message") or "")}
    if provider == "stripe":
        obj = ((event.get("data") or {}).get("object") or {})
        event_type = str(event.get("type") or "").lower()
        status = str(obj.get("status") or "").lower()
        if event_type.endswith(".paid"):
            status = "paid"
        elif event_type.endswith(".failed"):
            status = "failed"
        elif event_type.endswith(".canceled") or event_type.endswith(".cancelled"):
            status = "rejected"
        return {"event_id": str(event.get("id") or ""),
                "external_ref": str(obj.get("id") or ""),
                "status": status,
                "note": str(obj.get("failure_message") or obj.get("description") or "")}
    if provider == "wise":
        data = event.get("data") or {}
        resource = data.get("resource") if isinstance(data, dict) else None
        resource = resource if isinstance(resource, dict) else event
        raw_status = str(resource.get("status") or event.get("status") or "").lower()
        status = {"completed": "paid", "outgoing_payment_sent": "paid",
                  "failed": "failed", "cancelled": "rejected",
                  "canceled": "rejected", "rejected": "rejected"}.get(raw_status, raw_status)
        return {"event_id": str(event.get("id") or ""),
                "external_ref": str(resource.get("id") or resource.get("transfer_id") or ""),
                "status": status,
                "note": str(resource.get("failure_reason") or resource.get("error") or "")}
    return {}


def _stock_outbox_public(row: OrderErpStockOutbox) -> dict:
    """Redacted operational DTO; replay never exposes request credentials."""
    return {
        "id": row.id,
        "tenant_id": row.tenant_id,
        "order_id": row.order_id,
        "operation_key": row.operation_key,
        "product_id": row.product_id,
        "variant_id": row.variant_id,
        "qty": int(row.qty or 0),
        "mtype": row.mtype,
        "reason": row.reason,
        "status": row.status,
        "attempts": int(row.attempts or 0),
        "available_at": row.available_at.isoformat() if row.available_at else None,
        "last_error": row.last_error or "",
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }


async def _list_stock_outbox(request: Request, db, *, status: str = "",
                             order_id: str = "", limit: int = 100,
                             offset: int = 0) -> dict:
    """List ORDER-owned ERP stock deliveries for platform operations.

    An omitted tenant filter deliberately means all tenants: this route is
    reachable through the platform-admin facade, whose JWT is the global
    authorization boundary. Direct callers still need the internal token.
    """
    tenant_id = request.query_params.get("tenant_id", "").strip()
    stmt = select(OrderErpStockOutbox)
    count_stmt = select(func.count()).select_from(OrderErpStockOutbox)
    filters = []
    if tenant_id:
        filters.append(OrderErpStockOutbox.tenant_id == tenant_id)
    if status:
        if status not in {"pending", "processing", "failed", "sent", "dead"}:
            raise HTTPException(422, "invalid outbox status")
        filters.append(OrderErpStockOutbox.status == status)
    if order_id:
        filters.append(OrderErpStockOutbox.order_id == order_id.strip())
    if filters:
        stmt = stmt.where(*filters)
        count_stmt = count_stmt.where(*filters)
    total = await db.scalar(count_stmt)
    rows = (await db.scalars(stmt.order_by(OrderErpStockOutbox.updated_at.desc())
                             .offset(offset).limit(limit))).all()
    return {"total": int(total or 0), "limit": limit, "offset": offset,
            "items": [_stock_outbox_public(row) for row in rows]}


async def _replay_stock_outbox(outbox_id: str, db) -> dict:
    """Requeue one dead/failed delivery under a row lock.

    Resetting attempts is an explicit operator action that reopens the
    terminal dead-letter gate. Sent rows are immutable and repeated replay
    requests are harmless; processing rows are rejected to avoid racing a
    live worker lease.
    """
    row = await db.scalar(select(OrderErpStockOutbox).where(
        OrderErpStockOutbox.id == outbox_id).with_for_update())
    if not row:
        raise HTTPException(404, "ERP stock outbox row not found")
    if row.status == "sent":
        return {"ok": True, "replayed": False, "reason": "already_sent",
                "item": _stock_outbox_public(row)}
    if row.status == "processing":
        raise HTTPException(409, "ERP stock outbox row is being processed")
    previous = row.status
    if previous not in {"pending", "failed", "dead"}:
        raise HTTPException(409, f"cannot replay outbox row in {previous} state")
    row.status = "pending"
    row.attempts = 0
    row.available_at = datetime.utcnow()
    row.last_error = ""
    await db.commit()
    return {"ok": True, "replayed": previous != "pending",
            "previous_status": previous, "item": _stock_outbox_public(row)}


def _return_admin(row, order=None, buyer_email: str = "") -> dict:
    """Wire DTO for the platform RMA facade.

    The platform administrator is global, therefore RMA operations deliberately
    resolve by return id rather than by the platform-operated shop tenant.  The
    Order service remains the sole owner of both the RMA and its order rows.
    """
    decided_at = (
        row.approved_at if row.status == "approved"
        else (row.updated_at or row.created_at)
    ) if row.status in {"approved", "rejected"} else None
    return {
        "id": row.id, "tenant_id": row.tenant_id, "rma_no": row.rma_no,
        "order_id": row.order_id,
        "order_no": getattr(order, "order_no", "") or "",
        "buyer_email": buyer_email or getattr(order, "guest_email", "") or "",
        "status": row.status, "reason": row.reason, "items": row.items or [],
        "refund_amount_cents": int(row.refund_amount_cents or 0),
        "restock": bool(row.restock), "return_address": row.return_address or {},
        "carrier": row.carrier, "tracking_no": row.tracking_no,
        "note": row.note, "refund_id": row.refund_id,
        "decision_reason": row.decision_reason or "",
        "created_at": row.created_at.isoformat(),
        "received_at": row.received_at.isoformat() if row.received_at else None,
        "refunded_at": row.refunded_at.isoformat() if row.refunded_at else None,
        "reviewed_by": row.reviewed_by or "",
        "approved_at": row.approved_at.isoformat() if row.approved_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
        "audit": {
            "decision": row.status if row.status in {"approved", "rejected"} else "",
            "actor_id": row.reviewed_by or "",
            "decision_reason": row.decision_reason or "",
            "decided_at": decided_at.isoformat() if decided_at else None,
        },
    }


def _guard_return_transition(current: str, target: str) -> None:
    from MAPstore.backend.platform_services.shop_rma import (
        InvalidReturnTransition, ensure_transition,
    )
    try:
        ensure_transition(current, target)
    except InvalidReturnTransition as exc:
        raise HTTPException(409, str(exc)) from exc


async def _return_items(db, row):
    """Return persisted inspection rows, backfilling legacy JSON snapshots."""
    from MAPstore.backend.domain.commerce_order_models import ReturnRequestItem

    rows = list(await db.scalars(select(ReturnRequestItem).where(
        ReturnRequestItem.return_request_id == row.id)))
    if rows:
        return rows
    for item in row.items or []:
        item_id = str((item or {}).get("order_item_id") or "")
        qty = int((item or {}).get("qty") or 0)
        if item_id and qty > 0:
            child = ReturnRequestItem(
                tenant_id=row.tenant_id, return_request_id=row.id,
                order_item_id=item_id, requested_qty=qty,
            )
            db.add(child)
            rows.append(child)
    await db.flush()
    return rows


async def _restock_return(db, row, rows) -> int:
    """Restock only resellable received units through the Catalog boundary."""
    from MAPstore.backend.platform_services.shop_rma import RESELL
    from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
    from MAPstore.backend.domain.commerce_order_models import Order, OrderItem

    lines: list[dict] = []
    for inspection in rows:
        if (inspection.disposition or "") != RESELL:
            continue
        qty = max(0, int(inspection.received_qty or 0))
        if not qty:
            continue
        item = await db.get(OrderItem, inspection.order_item_id)
        if item:
            lines.append({"product_id": item.product_id,
                          "variant_id": item.variant_id or "", "qty": qty})
    if not lines:
        return 0
    order = await db.get(Order, row.order_id)
    if order is None:
        raise HTTPException(404, "order not found")
    seller_tenant_id = order.seller_tenant_id or order.tenant_id
    result = await catalog_client.adjust_stock(
        lines, tenant_id=seller_tenant_id, release=True,
        idempotency_key=f"return:{row.id}:restock", db=db)
    if not result.get("ok"):
        raise HTTPException(409, "return inventory restock rejected")
    from MAPstore.services.shop_order.erp_stock_outbox import enqueue_stock_adjustments
    await enqueue_stock_adjustments(
        db, tenant_id=seller_tenant_id, order_id=order.id, lines=lines,
        rollback=True, reason="退货验收入库",
        operation_key=f"return:{row.id}:restock")
    return sum(int(line["qty"]) for line in lines)


async def _return_received_ratio(db, row) -> tuple[int, int]:
    from MAPstore.backend.domain.commerce_order_models import ReturnRequestItem
    rows = list(await db.scalars(select(ReturnRequestItem).where(
        ReturnRequestItem.return_request_id == row.id)))
    if not rows or not any(item.disposition for item in rows):
        return 0, 0
    return (sum(max(0, int(item.received_qty or 0)) for item in rows),
            sum(max(0, int(item.requested_qty or 0)) for item in rows))


def _order_public(row, items=None) -> dict:
    return {"id": row.id, "order_no": row.order_no, "tenant_id": row.tenant_id,
            "seller_tenant_id": getattr(row, "seller_tenant_id", "") or row.tenant_id,
            "status": row.status, "currency": row.currency,
            "subtotal_cents": row.subtotal_cents, "shipping_fee_cents": row.shipping_fee_cents,
            "discount_cents": row.discount_cents, "tax_cents": row.tax_cents,
            "duty_cents": row.duty_cents, "total_cents": row.total_cents,
            "refunded_cents": row.refunded_cents, "guest_email": row.guest_email,
            "is_guest": not bool(row.user_id),
            "address": row.address or {}, "created_at": row.created_at.isoformat(),
            "paid_at": row.paid_at.isoformat() if row.paid_at else None,
            "items": [{"id": i.id, "product_id": i.product_id,
                       "product_name": i.product_name, "variant_id": i.variant_id,
                       "qty": i.qty, "unit_price_cents": i.unit_price_cents,
                       "shipped_qty": i.shipped_qty} for i in (items or [])]}


_TAX_KINDS = frozenset({"vat", "gst", "sales_tax"})
_INCOTERMS = frozenset({"DDP", "DDU"})


def _tax_rule_values(body: dict, *, current=None) -> dict:
    """Validate the public tax-rule contract in the ORDER authority.

    Country keys are ISO alpha-2 (or ``""`` for the tenant fallback rule),
    and the two enums are deliberately checked here rather than trusting a
    database string column.  This keeps the platform facade transport-only.
    """
    values = {key: body[key] for key in (
        "country", "name", "kind", "rate_bps", "duty_rate_bps",
        "de_minimis_cents", "de_minimis_waives_tax", "incoterm",
        "price_includes_tax", "shipping_taxable", "tax_id", "active")
        if key in body}
    if "country" in values:
        country = str(values["country"] or "").strip().upper()
        if country and (len(country) != 2 or not country.isalpha()):
            raise HTTPException(400, "country must be ISO alpha-2")
        values["country"] = country
    if "kind" in values:
        kind = str(values["kind"] or "").strip().lower()
        if kind not in _TAX_KINDS:
            raise HTTPException(400, "invalid tax rule kind")
        values["kind"] = kind
    if "incoterm" in values:
        incoterm = str(values["incoterm"] or "").strip().upper()
        if incoterm not in _INCOTERMS:
            raise HTTPException(400, "invalid incoterm")
        values["incoterm"] = incoterm
    for key in ("rate_bps", "duty_rate_bps"):
        if key in values:
            try:
                amount = int(values[key])
            except (TypeError, ValueError) as exc:
                raise HTTPException(422, f"{key} must be an integer") from exc
            if not 0 <= amount <= 10_000:
                raise HTTPException(422, f"{key} must be between 0 and 10000")
            values[key] = amount
    if "de_minimis_cents" in values:
        try:
            amount = int(values["de_minimis_cents"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(422, "de_minimis_cents must be an integer") from exc
        if amount < 0:
            raise HTTPException(422, "de_minimis_cents must be non-negative")
        values["de_minimis_cents"] = amount
    return values


def _tax_rule_public(row) -> dict:
    return {"id": row.id, "country": row.country, "name": row.name,
            "kind": row.kind, "rate_bps": row.rate_bps,
            "duty_rate_bps": row.duty_rate_bps,
            "de_minimis_cents": row.de_minimis_cents,
            "de_minimis_waives_tax": bool(row.de_minimis_waives_tax),
            "incoterm": row.incoterm,
            "price_includes_tax": bool(row.price_includes_tax),
            "shipping_taxable": bool(row.shipping_taxable),
            "tax_id": row.tax_id, "active": bool(row.active)}


@router.post("/payouts/webhook", dependencies=[Depends(verify_internal)])
async def payout_provider_callback(request: Request, db=Depends(get_db_for(ORDER))):
    """Exact provider route: internal transport plus original-byte signature.

    Do not arm a human management session for a signed provider delivery. The
    common dispatch body below still requires its independent provider verifier;
    all other management routes retain live Commerce manager authentication.
    """
    return await order_admin_dispatch("payouts/webhook", request, db)


@router.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"],
                 dependencies=[Depends(verify_internal)])
async def order_admin_dispatch(path: str, request: Request,
                               db=Depends(get_db)):
    """Compatibility adapter for legacy platform commerce administration.

    All reads/writes below use ORDER-owned models and the Order state machine;
    the platform process only forwards the request.
    """
    from MAPstore.backend.domain.commerce_order_models import Order, OrderItem, RefundRequest, ReturnRequest, ShippingZone, TaxRule, PaymentChannel, ShopCoupon, Shipment, TrackingEvent, SellerLedgerEntry, SellerPayout
    from MAPstore.services.shop_order.erp_internal_api import (
        CouponIn, PaymentMethodUpsertIn, RefundApprovalIn, ShipmentCreateIn,
        ShipmentLineIn, TaxRuleUpsertIn, coupon_usages, create_coupon,
        delete_coupon, list_coupons, list_payouts,
        approve_refund_request, apply_payout_webhook, settle_payout, settlement_ledger,
        settlement_summary,
        update_coupon, upsert_payment_method_internal)
    tid = _admin_tenant(request)
    parts = [p for p in path.strip("/").split("/") if p]
    method = request.method
    raw = await request.body()
    body = await request.json() if raw and method in {"POST", "PUT", "PATCH"} else {}

    audit_resources = {"refund-requests": (RefundRequest, "refund_request"),
                       "returns": (ReturnRequest, "return_request")}
    if method == "GET" and parts and parts[-1] == "audit":
        management_actor(db)
        if parts == ["after-sales", "audit"]:
            return await legacy_audit_feed(db, ORDER, request,
                                           entity_types=("refund_request", "return_request"))
        if len(parts) == 3 and parts[0] in {*audit_resources, "after-sales"}:
            candidates = (list(audit_resources.values()) if parts[0] == "after-sales"
                          else [audit_resources[parts[0]]])
            matches = [(row, kind) for model, kind in candidates
                       if (row := await db.get(model, parts[1])) is not None]
            if len(matches) > 1:
                raise HTTPException(409, "ambiguous entity id; use returns or refund-requests audit path")
            tenant = request.query_params.get("tenant_id", "")
            if matches and tenant and tenant != matches[0][0].tenant_id:
                raise HTTPException(422, "tenant_id does not match the resolved resource")
            if not matches and not tenant:
                raise HTTPException(404, "entity not found; tenant_id required for retained audits")
            return await legacy_audit_feed(
                db, ORDER, request, entity_types=(matches[0][1],) if matches else
                tuple(kind for _, kind in candidates), entity_id=parts[1],
                tenant_id=matches[0][0].tenant_id if matches else tenant)

    if parts[:1] == ["orders"]:
        if len(parts) == 1 and method == "GET":
            management_actor(db)
            params = _admin_list_params(
                request, "tenant_id", "status", "q", "since", "until", "limit", "offset")
            try:
                limit = int(params.get("limit", 200))
                offset = int(params.get("offset", 0))
            except (TypeError, ValueError) as exc:
                raise HTTPException(
                    422, "limit and offset must be integers") from exc
            if not 1 <= limit <= 500:
                raise HTTPException(422, "limit must be between 1 and 500")
            if not 0 <= offset <= 1_000_000:
                raise HTTPException(
                    422, "offset must be between 0 and 1000000")
            stmt, users = await _platform_order_query(request, db)
            total = int(await db.scalar(
                select(func.count()).select_from(stmt.subquery())) or 0)
            rows = (await db.scalars(stmt.order_by(Order.updated_at.desc(), Order.id)
                                     .offset(offset).limit(limit))).all()
            return {"orders": await _platform_order_records(db, rows, users),
                    "offset": offset, "limit": limit, "total": total,
                    "has_more": offset + len(rows) < total}
        if len(parts) == 2 and parts[1] == "erp-stock-outbox" and method == "GET":
            try:
                limit = min(max(int(request.query_params.get("limit", 100)), 1), 500)
                offset = max(int(request.query_params.get("offset", 0)), 0)
            except ValueError as exc:
                raise HTTPException(422, "limit and offset must be integers") from exc
            return await _list_stock_outbox(
                request, db, status=request.query_params.get("status", ""),
                order_id=request.query_params.get("order_id", ""),
                limit=limit, offset=offset)
        if (len(parts) == 4 and parts[1] == "erp-stock-outbox"
                and parts[3] == "replay" and method == "POST"):
            return await _replay_stock_outbox(parts[2], db)
        if len(parts) == 2 and parts[1] == "export.csv" and method == "GET":
            import csv
            import io
            management_actor(db)
            if "limit" in request.query_params or "offset" in request.query_params:
                raise HTTPException(422, "CSV exports do not accept limit or offset; narrow the filters")
            stmt, users = await _platform_order_query(request, db)
            total = int(await db.scalar(
                select(func.count()).select_from(stmt.subquery())) or 0)
            if total > _ORDER_EXPORT_LIMIT:
                raise HTTPException(422, f"CSV export exceeds {_ORDER_EXPORT_LIMIT} orders; narrow the filters")
            rows = (await db.scalars(stmt.order_by(Order.updated_at.desc(), Order.id)
                                     .limit(_ORDER_EXPORT_LIMIT + 1))).all()
            # Recheck a sentinel as well as count, so concurrent inserts cannot
            # turn the safety bound into a silently truncated successful export.
            if len(rows) > _ORDER_EXPORT_LIMIT:
                raise HTTPException(422, f"CSV export exceeds {_ORDER_EXPORT_LIMIT} orders; narrow the filters")
            records = await _platform_order_records(db, rows, users, details=False)
            buf = io.StringIO()
            writer = csv.writer(buf)
            writer.writerow(["订单号", "状态", "币种", "小计(元)", "运费(元)",
                             "税费(元)", "关税(元)", "总额(元)", "下单时间",
                             "支付时间", "买家邮箱", "收件人", "电话", "国家",
                             "详细地址"])
            for item in records:
                address = item.get("address") or {}
                writer.writerow([
                    item.get("order_no", ""), item.get("status", ""),
                    item.get("currency", ""),
                    f'{int(item.get("subtotal_cents") or 0) / 100:.2f}',
                    f'{int(item.get("shipping_fee_cents") or 0) / 100:.2f}',
                    f'{int(item.get("tax_cents") or 0) / 100:.2f}',
                    f'{int(item.get("duty_cents") or 0) / 100:.2f}',
                    f'{int(item.get("total_cents") or 0) / 100:.2f}',
                    item.get("created_at") or "", item.get("paid_at") or "",
                    item.get("buyer_email") or "", address.get("name", ""),
                    address.get("phone", ""), address.get("country", ""),
                    ", ".join(str(value) for value in
                              (address.get("line1"), address.get("line2"),
                               address.get("city"), address.get("state"),
                               address.get("zip")) if value),
                ])
            return Response(("\ufeff" + buf.getvalue()).encode("utf-8"),
                            media_type="text/csv",
                            headers={"Content-Disposition": "attachment; filename=orders_export.csv"})
        if len(parts) == 3 and parts[2] == "refund" and method == "POST":
            # The old platform-admin adapter has only the shared service
            # token. Money mutations must enter through the signed ERP route.
            raise HTTPException(403, "store operations require a dedicated store account")
        if len(parts) == 3 and parts[2] == "ship" and method == "POST":
            from MAPstore.services.shop_order.erp_internal_api import create_shipment
            # Platform admin is globally authorized. Resolve the Order-owned
            # seller scope from the row; buyer tenant_id is not the shop owner.
            order = await db.scalar(select(Order).where(Order.id == parts[1]))
            if not order: raise HTTPException(404, "order not found")
            items = body.get("items") or [{"order_item_id": i.id, "qty": i.qty - i.shipped_qty}
                                           for i in (await db.scalars(select(OrderItem).where(OrderItem.order_id == order.id))).all()
                                           if i.qty > i.shipped_qty]
            req = ShipmentCreateIn(order_id=order.id, carrier=body.get("carrier", ""),
                                   tracking_no=body.get("tracking_no", ""),
                                   warehouse_id=body.get("warehouse_id", ""),
                                   items=[ShipmentLineIn(**i) for i in items])
            owner_tenant_id = order.seller_tenant_id or order.tenant_id
            return await create_shipment(req, tenant_id=owner_tenant_id, db=db)

    if parts[:1] == ["refund-requests"]:
        from MAPstore.services.shop_order.erp_internal_api import _refund_snapshot
        if len(parts) == 1:
            stmt = select(RefundRequest, Order.order_no).join(
                Order, Order.id == RefundRequest.order_id)
            status = request.query_params.get("status", "")
            if status:
                stmt = stmt.where(RefundRequest.status == status)
            rows = (await db.execute(stmt.order_by(
                RefundRequest.created_at.desc()).limit(200))).all()
            return {"refund_requests": [
                _refund_snapshot(row, order_no=order_no)
                for row, order_no in rows
            ]}
        if len(parts) == 3 and parts[2] in {"approve", "reject"} and method == "POST":
            rr = await db.scalar(select(RefundRequest).join(
                Order, Order.id == RefundRequest.order_id).where(
                    RefundRequest.id == parts[1]).with_for_update())
            if not rr:
                raise HTTPException(404, "refund request not found")
            if rr.status != "pending":
                raise HTTPException(409, f"request already {rr.status}")
            order = await db.get(Order, rr.order_id)
            approved = parts[2] == "approve"
            decision_reason = decision_text(body.get("reason") or body.get("note"), required=True)
            actor = management_actor(db)
            record_management_event(
                db, tenant_id=rr.tenant_id, entity_type="refund_request", entity_id=rr.id,
                action=f"platform_after_sales.refund-requests.{parts[2]}",
                before={"status": rr.status}, after={"status": "approved" if approved else "rejected",
                                                       "amount_cents": rr.amount_cents},
                reason=decision_reason, previous_reason=rr.decision_reason)
            if approved:
                # Reuse the same Order-owned money workflow that powers ERP.
                # This in-process context comes from live manager authority,
                # never forwarded ERP/operator headers. Queue the event BEFORE
                # the helper's commit so financial facts and audit are atomic.
                from MAPstore.runtime.internal_service_auth import InternalServiceContext
                from time import time
                from uuid import uuid4
                owner_tenant_id = order.seller_tenant_id or order.tenant_id
                result = await approve_refund_request(
                    parts[1], RefundApprovalIn(
                        actor_id=actor.actor_id,
                        decision_reason=decision_reason,
                        operation_key=f"platform:refund:{parts[1]}:approved"),
                    owner_tenant_id, db=db, internal=InternalServiceContext(
                        service="commerce-platform-manager", tenant_id=owner_tenant_id,
                        operator_id=actor.actor_id, issued_at=int(time()), nonce=str(uuid4())))
                return {**result, "ok": True, "decision_reason": decision_reason}
            else:
                rr.status = "rejected"
                rr.decision_reason = decision_reason
                rr.decision_operation_key = f"platform:refund:{parts[1]}:rejected"
            rr.reviewed_by = actor.actor_id
            rr.reviewed_at = datetime.utcnow()
            await db.commit()
            from MAPstore.backend.platform_services.shop_mail import notify_refund_result
            await notify_refund_result(db, order, approved)
            return {**_refund_snapshot(rr, order_no=order.order_no),
                    "ok": True,
                    "refund_id": rr.refund_id or "",
                    "decision_reason": decision_reason}

    if parts[:1] == ["returns"]:
        # A platform admin is global; tenant_id here is only the caller's
        # platform shop context and must not hide seller RMA records.
        stmt = select(ReturnRequest)
        if len(parts) == 1 and method == "GET":
            status = request.query_params.get("status")
            if status: stmt = stmt.where(ReturnRequest.status == status)
            rows = (await db.scalars(stmt.order_by(ReturnRequest.created_at.desc()).limit(200))).all()
            orders = {order.id: order for order in (await db.scalars(select(Order).where(
                Order.id.in_({row.order_id for row in rows})))).all()} if rows else {}
            from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
            buyers: dict[str, str] = {}
            for row in rows:
                if row.user_id and row.user_id not in buyers and platform_client.remote:
                    buyers[row.user_id] = (await platform_client.user_brief(row.user_id)).get("email", "")
            return {"returns": [_return_admin(row, orders.get(row.order_id),
                                                buyers.get(row.user_id, "")) for row in rows]}
        if (len(parts) == 3 and parts[2] in {"approve", "reject", "receive", "refund"}
                and method == "POST"):
            row = await db.scalar(select(ReturnRequest).where(
                ReturnRequest.id == parts[1]).with_for_update())
            if not row: raise HTTPException(404, "return not found")
            order = await db.get(Order, row.order_id)
            action = parts[2]
            target = {"approve": "approved", "reject": "rejected",
                      "receive": "received", "refund": "refunded"}[action]
            _guard_return_transition(row.status, target)
            before = {"status": row.status, "refund_amount_cents": row.refund_amount_cents,
                      "restock": row.restock}
            previous_reason = row.decision_reason
            reason = decision_text(body.get("reason") or body.get("note"))
            note = decision_text(body.get("note"))
            row.decision_reason = reason
            row.decision_operation_key = f"platform:return:{row.id}:{action}"
            row.reviewed_by = management_actor(db).actor_id
            row.updated_at = datetime.utcnow()
            if action == "approve":
                address = body.get("return_address") or {}
                if not address:
                    raise HTTPException(400, "return_address required so the buyer knows where to ship the goods back")
                row.return_address = address
                row.restock = bool(body.get("restock", True))
                requested_amount = body.get("refund_amount_cents")
                if requested_amount is not None:
                    order = await db.get(Order, row.order_id)
                    if order and int(requested_amount) > int(order.total_cents or 0):
                        raise HTTPException(400, "refund amount exceeds order total")
                    row.refund_amount_cents = int(requested_amount)
                row.note = note or row.note
                row.approved_at = datetime.utcnow()
            elif action == "reject":
                row.note = note
            elif action == "receive":
                from MAPstore.backend.platform_services import shop_rma
                items = await _return_items(db, row)
                from MAPstore.runtime.management_audit import MAX_OPERATIONS
                if len(items) > MAX_OPERATIONS:
                    raise HTTPException(422, "return inspection exceeds audit item bounds")
                inspections = body.get("items") or []
                by_item = {item.order_item_id: item for item in items}
                if inspections:
                    for payload in inspections:
                        item = by_item.get(str(payload.get("order_item_id") or ""))
                        if not item:
                            raise HTTPException(400, "order item not in this return")
                        received = int(payload.get("received_qty", 0))
                        condition = str(payload.get("condition") or "")
                        disposition = str(payload.get("disposition") or "")
                        try:
                            shop_rma.validate_inspection(received, item.requested_qty,
                                                         condition, disposition)
                        except ValueError as exc:
                            raise HTTPException(400, str(exc)) from exc
                        item.received_qty = received
                        item.condition = condition
                        item.disposition = disposition
                        item.note = decision_text(payload.get("note"))
                elif row.restock:
                    for item in items:
                        item.received_qty = item.requested_qty
                        item.disposition = shop_rma.RESELL
                row.received_at = datetime.utcnow()
                row.status = target
                restocked = await _restock_return(db, row, items)
                record_management_event(
                    db, tenant_id=row.tenant_id, entity_type="return_request", entity_id=row.id,
                    action=f"platform_after_sales.returns.{action}", before=before,
                    after={"status": target, "restock": row.restock}, reason=reason,
                    note=note, previous_reason=previous_reason,
                    inspections=[{"order_item_id": item.order_item_id,
                        "requested_qty": item.requested_qty, "received_qty": item.received_qty,
                        "condition": item.condition, "disposition": item.disposition,
                        "note": item.note} for item in items])
                await db.commit()
                return {**_return_admin(row), "restocked_units": restocked,
                        "inspection": [{"order_item_id": item.order_item_id,
                                        "requested_qty": item.requested_qty,
                                        "received_qty": item.received_qty,
                                        "condition": item.condition,
                                        "disposition": item.disposition,
                                        "note": item.note} for item in items]}
            elif action == "refund":
                from MAPstore.services.shop_order.refund_service import execute_order_refund
                from MAPstore.backend.platform_services.shop_tax import _round_div
                order = await db.get(Order, row.order_id)
                if not order:
                    raise HTTPException(404, "order not found")
                received, requested = await _return_received_ratio(db, row)
                full = max(0, int(row.refund_amount_cents or 0))
                amount = full if requested <= 0 or received >= requested else _round_div(full * received, requested)
                refund, _ = await execute_order_refund(db, order, amount, restock=False)
                row.refund_id = refund.get("id", "")
                row.refunded_at = datetime.utcnow()
            row.status = target
            record_management_event(
                db, tenant_id=row.tenant_id, entity_type="return_request", entity_id=row.id,
                action=f"platform_after_sales.returns.{action}", before=before,
                after={"status": target, "amount_cents": row.refund_amount_cents,
                       "restock": row.restock}, reason=reason, note=note,
                previous_reason=previous_reason)
            await db.commit()
            return _return_admin(row, order=order)

    if parts[:1] == ["coupons"]:
        if len(parts) == 1 and method == "GET":
            return await list_coupons(tenant_id=tid, limit=200, db=db)
        if len(parts) == 1 and method == "POST":
            return await create_coupon(CouponIn(**body), tenant_id=tid, db=db)
        if len(parts) == 2 and parts[1] != "" and method == "PUT":
            return await update_coupon(parts[1], CouponIn(**body), tenant_id=tid, db=db)
        if len(parts) == 2 and method == "DELETE":
            return await delete_coupon(parts[1], tenant_id=tid, db=db)
        if len(parts) == 3 and parts[2] == "usages":
            return await coupon_usages(parts[1], tenant_id=tid, limit=500, db=db)

    if parts[:1] == ["shipping-zones"]:
        stmt = select(ShippingZone).where(ShippingZone.tenant_id == tid)
        if len(parts) == 1 and method == "GET":
            rows = (await db.scalars(stmt)).all()
            return {"zones": [_shipping_zone_public(z) for z in rows]}
        values = _shipping_zone_values(body)
        row = await db.scalar(select(ShippingZone).where(
            ShippingZone.id == (parts[1] if len(parts) == 2 else ""), ShippingZone.tenant_id == tid)) if len(parts) == 2 else None
        if method == "POST": row = ShippingZone(tenant_id=tid, **values); db.add(row)
        elif not row: raise HTTPException(404, "shipping zone not found")
        elif method == "DELETE":
            from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
            references = await catalog_client.shipping_zone_references(
                tenant_id=tid, zone_id=row.id)
            if references.get("referenced"):
                raise HTTPException(409, "shipping zone is used by products")
            await db.delete(row)
        else:
            minimum = int(values.get("transit_min_business_days",
                                     row.transit_min_business_days or 0))
            maximum = int(values.get("transit_max_business_days",
                                     row.transit_max_business_days or 0))
            if minimum > maximum:
                raise HTTPException(422, "transit_min_business_days cannot exceed transit_max_business_days")
            for key, value in values.items(): setattr(row, key, value)
        await db.commit()
        if method == "DELETE":
            return {"id": row.id, "ok": True}
        return {**_shipping_zone_public(row), "ok": True}

    if parts[:1] == ["payment-channels"]:
        if len(parts) == 1 and method == "GET":
            from MAPstore.core.secret_box import SecretBoxError, get_secret_box
            rows = (await db.scalars(select(PaymentChannel).order_by(
                PaymentChannel.priority, PaymentChannel.provider))).all()
            try: configured = get_secret_box() is not None
            except SecretBoxError: configured = False
            return {"channels": [_channel_public(row) for row in rows],
                    "secret_box_configured": configured}
        if len(parts) == 1 and method == "POST":
            provider = _validate_channel_body(body)
            if await db.scalar(select(PaymentChannel.id).where(PaymentChannel.provider == provider)):
                raise HTTPException(409, "payment channel already exists")
            row = PaymentChannel(provider=provider,
                                 display_name=body.get("display_name", ""),
                                 enabled=body.get("enabled", False),
                                 countries=_channel_codes(body.get("countries", []), 2),
                                 currencies=_channel_codes(body.get("currencies", []), 3),
                                 priority=body.get("priority", 100),
                                 capabilities=body.get("capabilities", {}))
            if body.get("secret"): _store_channel_secret(row, str(body["secret"]))
            db.add(row)
            try: await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise HTTPException(409, "payment channel already exists") from exc
            return _channel_public(row)
        if len(parts) == 2 and method in {"PUT", "DELETE"}:
            row = await db.scalar(select(PaymentChannel).where(
                PaymentChannel.provider == parts[1]))
            if not row: raise HTTPException(404, "payment channel not found")
            if method == "DELETE":
                if row.enabled: raise HTTPException(409, "disable the channel before deleting it")
                await db.delete(row); await db.commit(); return {"ok": True}
            provider = _validate_channel_body(body)
            if provider != parts[1]: raise HTTPException(400, "provider is immutable; create a new channel")
            row.display_name = body.get("display_name", "")
            row.enabled = bool(body.get("enabled", False))
            row.countries = _channel_codes(body.get("countries", []), 2)
            row.currencies = _channel_codes(body.get("currencies", []), 3)
            row.priority = int(body.get("priority", 100))
            row.capabilities = body.get("capabilities", {})
            if body.get("clear_secret"): row.secret_ciphertext = row.secret_masked = row.key_version = ""
            elif body.get("secret"): _store_channel_secret(row, str(body["secret"]))
            await db.commit(); return _channel_public(row)
        if len(parts) == 3 and parts[2] == "probe":
            from MAPstore.backend.platform_services.payment import get_payment_provider
            row = await db.scalar(select(PaymentChannel).where(PaymentChannel.provider == parts[1]))
            if not row: raise HTTPException(404, "payment channel not found")
            instance = await get_payment_provider(db, row.provider)
            result = await instance.ping()
            row.last_error = "" if result.get("ok") else str(result.get("error") or "probe failed")[:500]
            await db.commit()
            response = _channel_public(row)
            response.update(ok=bool(result.get("ok")), error=row.last_error)
            return response

    if parts[:1] == ["tax-rules"]:
        if len(parts) == 1 and method == "GET":
            rows = (await db.scalars(select(TaxRule).where(TaxRule.tenant_id == tid))).all()
            rules = [_tax_rule_public(row) for row in rows]
            return {"tax_rules": rules, "rules": rules}
        if len(parts) == 1 and method == "POST":
            values = _tax_rule_values(body)
            country = values.get("country", "")
            duplicate = await db.scalar(select(TaxRule.id).where(
                TaxRule.tenant_id == tid, TaxRule.country == country))
            if duplicate:
                raise HTTPException(409, "tax rule already exists for country")
            row = TaxRule(tenant_id=tid, **values)
            db.add(row)
            try:
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise HTTPException(409, "tax rule already exists for country") from exc
            return _tax_rule_public(row)
        if len(parts) == 2 and method in {"PUT", "DELETE"}:
            row = await db.scalar(select(TaxRule).where(TaxRule.id == parts[1], TaxRule.tenant_id == tid))
            if not row: raise HTTPException(404, "tax rule not found")
            if method == "DELETE": await db.delete(row); await db.commit(); return {"ok": True}
            values = _tax_rule_values(body, current=row)
            if "country" in values:
                duplicate = await db.scalar(select(TaxRule.id).where(
                    TaxRule.tenant_id == tid, TaxRule.country == values["country"],
                    TaxRule.id != row.id))
                if duplicate:
                    raise HTTPException(409, "tax rule already exists for country")
            for key, value in values.items():
                setattr(row, key, value)
            try:
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise HTTPException(409, "tax rule already exists for country") from exc
            return _tax_rule_public(row)

    if parts[:1] == ["shipments"] and len(parts) == 3 and parts[2] == "tracking":
        from MAPstore.services.shop_order.erp_internal_api import shipment_tracking
        return await shipment_tracking(parts[1], tenant_id=tid, db=db)

    if parts[:2] == ["shops", ""] or parts[:1] == ["shops"]:
        # Seller settlement tables remain Order-owned; all service calls below
        # are local ORDER RPC implementations, never platform ORM access.
        if len(parts) == 3 and parts[2] == "settlement":
            return {**await settlement_summary(tenant_id=parts[1], db=db),
                    "recent": (await settlement_ledger(tenant_id=parts[1], limit=20, db=db)).get("entries", [])}

    if parts[:1] == ["payouts"]:
        target = request.query_params.get("tenant_id", "").strip()
        if len(parts) == 1 and method == "GET":
            management_actor(db)
            params = _admin_list_params(request, "tenant_id", "status", "page", "page_size")
            try:
                page = int(params.get("page", 1))
                page_size = int(params.get("page_size", 200))
            except (TypeError, ValueError) as exc:
                raise HTTPException(422, "page and page_size must be integers") from exc
            if page < 1 or not 1 <= page_size <= 500:
                raise HTTPException(422, "page must be positive and page_size between 1 and 500")
            offset = (page - 1) * page_size
            if offset > 1_000_000:
                raise HTTPException(422, "payout page offset cannot exceed 1000000")
            stmt = select(SellerPayout)
            if target:
                stmt = stmt.where(SellerPayout.tenant_id == target)
            status = params.get("status", "").strip()
            if status:
                stmt = stmt.where(SellerPayout.status == status)
            total = int(await db.scalar(
                select(func.count()).select_from(stmt.subquery())) or 0)
            rows = (await db.scalars(stmt.order_by(SellerPayout.created_at.desc(), SellerPayout.id)
                                     .offset(offset).limit(page_size))).all()
            from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
            shops: dict[str, dict] = {}
            for tenant_id in dict.fromkeys(row.tenant_id for row in rows):
                shops[tenant_id] = await platform_client.seller_shop_by_tenant(
                    tenant_id)
            return {"total": total, "page": page, "page_size": page_size,
                    "has_more": offset + len(rows) < total, "payouts": [{
                "id": row.id, "tenant_id": row.tenant_id,
                "store_name": shops.get(row.tenant_id, {}).get(
                    "store_name", ""),
                "amount_cents": int(row.amount_cents or 0),
                "currency": row.currency, "status": row.status,
                "method": row.method,
                "account_info": row.account_info or "",
                "seller_note": row.seller_note or "",
                "admin_note": row.admin_note or "",
                "external_ref": row.external_ref or "",
                "created_at": row.created_at.isoformat(),
                "settled_at": row.settled_at.isoformat()
                if row.settled_at else None,
            } for row in rows]}
        if len(parts) == 2 and parts[1] == "webhook" and method == "POST":
            # Provider webhooks are authenticated by their signature, not by a
            # platform-admin JWT.  ``raw`` is the exact bytes received from
            # the provider; parsing it before verification would invalidate
            # Stripe's signed-body semantics.
            provider = str(request.headers.get("x-payout-provider") or
                           body.get("provider") or "").strip().lower()
            if not provider:
                # Real provider payloads do not carry our internal provider
                # label. Infer it from the signature header first, then from
                # the explicitly configured production channel.
                if request.headers.get("stripe-signature"):
                    provider = "stripe"
                elif request.headers.get("x-signature-sha256"):
                    provider = "wise"
                elif request.headers.get("paypal-transmission-sig"):
                    provider = "paypal"
                else:
                    provider = (settings.PAYOUT_PROVIDER or "").strip().lower()
            if provider not in {"stripe", "wise", "paypal"}:
                raise HTTPException(400, "unsupported payout webhook provider")
            from MAPstore.backend.platform_services.payout_gateway import (
                gateway_for_provider,
            )
            signature = _payout_webhook_signature(request, provider)
            event = gateway_for_provider(provider).verify_webhook(raw, signature)
            verified = event is not None
            if event is None:
                # Existing non-production sandbox fixtures submit the already
                # normalized DTO without a provider signature.  This path is
                # deliberately impossible in production; real provider
                # payloads must pass the gateway verifier above.
                if not (settings.ENV != "production" and settings.PAYOUT_SANDBOX
                        and not signature and body.get("external_ref")
                        and body.get("status")):
                    raise HTTPException(400, "invalid payout webhook signature")
                event = body
            normalized = _normalize_payout_webhook(event, provider)
            if verified and not normalized.get("event_id"):
                raise HTTPException(422, "payout webhook has no event id")
            external_ref = normalized.get("external_ref", "")
            status = normalized.get("status", "")
            if not external_ref:
                raise HTTPException(422, "payout webhook has no external reference")
            if status not in {"paid", "failed", "rejected"}:
                # A validly signed, unrelated provider event is acknowledged
                # explicitly, never as an empty downstream response.
                return {"ok": True, "updated": False, "ignored": True,
                        "reason": "unsupported payout event status"}
            payout = await apply_payout_webhook(
                db, external_ref, status, normalized.get("note", ""))
            if payout is None:
                # Unknown transfer ids are an integration error, not a success
                # acknowledgement: the provider/operator must see it.
                raise HTTPException(404, "payout not found for external reference")
            await db.commit()
            return {"ok": True, "updated": True, "payout": {
                "id": payout.id, "tenant_id": payout.tenant_id,
                "amount_cents": int(payout.amount_cents or 0),
                "currency": payout.currency, "status": payout.status,
                "external_ref": payout.external_ref or "",
                "admin_note": payout.admin_note or "",
            }}
        if (len(parts) == 3 and parts[2] == "settle"
                and method == "POST"):
            payout = await db.scalar(select(SellerPayout).where(
                SellerPayout.id == parts[1]).with_for_update())
            if not payout:
                raise HTTPException(404, "payout not found")
            approve = body.get("approve")
            if not isinstance(approve, bool):
                raise HTTPException(422, "approve must be a boolean")
            payout = await settle_payout(
                db, payout, approve, str(body.get("admin_note") or ""))
            await db.commit()
            return {"ok": True, "payout": {
                "id": payout.id, "tenant_id": payout.tenant_id,
                "amount_cents": int(payout.amount_cents or 0),
                "currency": payout.currency, "status": payout.status,
                "method": payout.method,
                "seller_note": payout.seller_note or "",
                "admin_note": payout.admin_note or "",
                "external_ref": payout.external_ref or "",
                "created_at": payout.created_at.isoformat(),
                "settled_at": payout.settled_at.isoformat()
                if payout.settled_at else None,
            }}

    raise HTTPException(404, "order admin route not found")
