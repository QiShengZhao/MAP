"""ERP routes for YunExpress probes and explicit automatic booking."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from MAPstore.backend.domain.erp_models import ErpCarrier, ErpFulfillmentBatch, ErpFulfillmentItem
from MAPstore.backend.domain.fulfillment_saga_models import (
    ErpFulfillmentSaga,
    ErpYunExpressBookingReceipt,
)
from MAPstore.backend.platform_services.yunexpress_client import normalize_country_code
from MAPstore.services.shop_erp import api as erp_api
from MAPstore.services.shop_erp.carrier_routing import _api_type
from MAPstore.services.shop_erp.yunexpress_integration import (
    create_yunexpress_waybill, parse_carrier_config, probe_yunexpress,
    list_yunexpress_products, list_yunexpress_products_for_country,
    recover_yunexpress_waybill,
)
from MAPstore.services.shop_erp.order_client import erp_order_client

router = APIRouter(prefix="/v1/erp", tags=["shop-erp-yunexpress"])


# A provider create is not part of the ERP database transaction.  These are
# deliberately explicit booking-only states: ``partial`` is already used by
# the handover/shipment saga and must not be overloaded to mean "some labels
# were issued".  Keeping the two workflows distinct leaves a partially booked
# batch cancellable until an operator explicitly hands a parcel to the
# carrier.
_BOOKABLE_ITEM_STATUSES = frozenset({
    "pending", "printed", "booked", "booking_failed",
})
_BOOKING_CANCEL_STATES = frozenset({
    "cancel_pending", "cancel_failed", "cancel_review", "cancelled",
})
_BOOKING_PROVIDER_LEASE = timedelta(seconds=90)


@router.get("/carriers/yunexpress/readiness")
@router.get("/carriers/yunexpress/probe")
async def yunexpress_readiness(auth=Depends(erp_api._erp_operator)):
    """Secret-free, read-only provider readiness check."""
    del auth
    report = (await probe_yunexpress()).as_dict()
    # Keep the body useful to probes while making the HTTP status fail closed.
    from fastapi.responses import JSONResponse
    return JSONResponse(report, status_code=200 if report["ok"] else 503)


@router.get("/carriers/yunexpress/products")
async def yunexpress_products(auth=Depends(erp_api._erp_operator)):
    """Return the allow-listed YunExpress service-product catalog."""
    del auth
    try:
        products = await list_yunexpress_products()
    except Exception as exc:  # noqa: BLE001 - provider detail stays private
        raise HTTPException(503, "YunExpress product catalog unavailable") from exc
    return {"provider": "yunexpress", "products": products}


class YunExpressBookIn(BaseModel):
    order_ids: list[str] = Field(default_factory=list, max_length=500)


async def _booking_intent(db, *, tenant_id: str, batch_id: str,
                          order_id: str,
                          carrier: str = "yunexpress") -> ErpFulfillmentSaga:
    """Commit a durable provider booking intent before remote I/O."""
    operation_key = f"fulfillment:{batch_id}:{order_id}"
    existing = await db.scalar(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.tenant_id == tenant_id,
        ErpFulfillmentSaga.operation_key == operation_key))
    if existing is not None:
        if not existing.carrier:
            existing.carrier = carrier
            await db.commit()
        return existing
    intent = ErpFulfillmentSaga(
        tenant_id=tenant_id, batch_id=batch_id, order_id=order_id,
        operation_key=operation_key, status="booking", tracking_no="",
        carrier=carrier, items=[])
    db.add(intent)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        existing = await db.scalar(select(ErpFulfillmentSaga).where(
            ErpFulfillmentSaga.tenant_id == tenant_id,
            ErpFulfillmentSaga.operation_key == operation_key))
        if existing is None:
            raise
        return existing
    return intent


async def _authoritative_declarations(detail: dict, tenant_id: str, *,
                                      db=None) -> list[dict]:
    """Enrich immutable Order lines with Catalog-owned physical facts.

    Order owns price, currency and quantity.  Catalog owns current product/SKU
    weights and customs metadata.  YunExpress booking needs both; a missing or
    zero physical weight is a hard validation error rather than an invented
    parcel weight.
    """
    lines = [i for i in detail.get("items", []) if (i.get("sale_snapshot") or {}).get("kind") not in {"digital", "subscription"}]
    product_ids = list(dict.fromkeys(
        str(line.get("product_id") or "").strip() for line in lines
        if str(line.get("product_id") or "").strip()))
    products: dict[str, dict] = {}
    for product_id in product_ids:
        product = await erp_api.catalog_client.product(
            tenant_id=tenant_id, product_id=product_id, db=db)
        if product is None:
            raise ValueError("YunExpress product snapshot is unavailable")
        products[product_id] = product
    variants = await erp_api.catalog_client.variants(
        tenant_id=tenant_id, product_ids=product_ids,
        include_inactive=True, db=db) if product_ids else []
    variants_by_id = {str(row.get("id") or ""): row for row in variants}

    result: list[dict] = []
    for line in lines:
        product_id = str(line.get("product_id") or "").strip()
        product = products.get(product_id)
        if product is None:
            raise ValueError("YunExpress order item product_id is required")
        variant = variants_by_id.get(str(line.get("variant_id") or ""), {})
        weight_g = int(variant.get("weight_g") or product.get("weight_g") or 0)
        if weight_g <= 0:
            raise ValueError("YunExpress item unit_weight_g is required")
        result.append({
            **line,
            "sku_code": (str(line.get("variant_sku") or "").strip()
                         or product_id),
            "unit_weight_g": weight_g,
            "hs_code": str(product.get("hs_code") or "").strip(),
            "country_of_origin": str(
                product.get("country_of_origin") or "").strip().upper(),
        })
    return result


def _destination_country_code(detail: dict) -> str:
    """Read the canonical ISO alpha-2 destination from the Order address.

    YunExpress product eligibility is destination-specific.  This deliberately
    accepts only the Order-owned recipient address instead of a carrier config
    default, so a malformed or missing country cannot turn into a global
    provider catalog query.
    """
    address = detail.get("address")
    if not isinstance(address, dict):
        raise ValueError("YunExpress destination country must be ISO alpha-2")
    return normalize_country_code(
        address.get("country") or address.get("country_code")
        or address.get("countryCode"), label="destination country")


async def _require_destination_service(
        detail: dict, service_code: str, *,
        products_by_country: dict[str, set[str]]) -> str:
    """Fail closed unless YunExpress currently lists this service for the country.

    ``products_by_country`` is request-scoped: it removes duplicate provider
    reads for a batch with several deliveries to one country, while ensuring a
    new booking request never trusts a stale catalog cache.
    """
    try:
        country = _destination_country_code(detail)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc

    available_codes = products_by_country.get(country)
    if available_codes is None:
        try:
            products = await list_yunexpress_products_for_country(country)
        except ValueError as exc:
            # Validation must be mapped to a booking conflict rather than a
            # provider outage.  The helper validates before it performs I/O.
            raise HTTPException(409, str(exc)) from exc
        except Exception as exc:  # noqa: BLE001 - provider detail stays private
            raise HTTPException(
                503, "YunExpress destination product catalog unavailable") from exc
        if not isinstance(products, list):
            raise HTTPException(
                503, "YunExpress destination product catalog unavailable")
        available_codes = {
            str(product.get("code") or "").strip()
            for product in products
            if isinstance(product, dict)
            and str(product.get("code") or "").strip()
        }
        products_by_country[country] = available_codes

    if service_code not in available_codes:
        raise HTTPException(
            409, "YunExpress service_code is unavailable for destination")
    return country


def _booking_payload_sha256(*, order: dict, items: list[dict],
                            service_code: str,
                            customer_order_number: str) -> str:
    """Fingerprint the normalized carrier-call identity without retaining PII.

    The request itself contains a recipient address and possibly guest contact
    details.  ERP needs a durable integrity anchor for that request, not a
    second copy of the sensitive data, so only the canonical SHA-256 is
    persisted.  ``create_yunexpress_waybill`` calls
    ``client.create_order(reference, payload)``; this fingerprint deliberately
    hashes both the separately transmitted reference and the exact normalized
    payload shape, rather than falsely treating the reference as a payload
    field.
    """
    request_identity = {
        "reference": customer_order_number,
        "payload": {
            "service_product_code": service_code,
            "order": dict(order),
            "receiver": dict(order.get("address") or {}),
            "items": [dict(item) for item in items],
        },
    }
    encoded = json.dumps(
        request_identity, ensure_ascii=False, sort_keys=True,
        separators=(",", ":"), default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


async def _record_booking_receipt(
        db, *, tenant_id: str, batch_id: str, saga_id: str, order_id: str,
        service_code: str, customer_order_no: str, destination_country: str,
        tracking_no: str, payload_sha256: str,
        provider_accepted_at: datetime) -> ErpYunExpressBookingReceipt:
    """Create or validate one immutable provider-issued booking receipt.

    The locked saga row serializes ordinary booking retries.  The receipt's
    unique constraints are a second line of defence for crashes or manually
    replayed requests.  Existing evidence is never rewritten: if a provider
    result conflicts with the prior service/order/tracking fingerprint, the
    caller must stop for manual investigation rather than silently changing a
    delivery record.
    """
    if (not service_code.strip() or not customer_order_no.strip()
            or destination_country != destination_country.upper()
            or len(destination_country) != 2 or not tracking_no.strip()
            or len(payload_sha256) != 64):
        raise ValueError("YunExpress booking receipt fields are invalid")
    receipt = await db.scalar(select(ErpYunExpressBookingReceipt).where(
        ErpYunExpressBookingReceipt.tenant_id == tenant_id,
        ErpYunExpressBookingReceipt.saga_id == saga_id,
    ).with_for_update())
    expected = {
        "batch_id": batch_id,
        "order_id": order_id,
        "provider": "yunexpress",
        "service_code": service_code,
        "customer_order_no": customer_order_no,
        "destination_country": destination_country,
        "tracking_no": tracking_no,
        "payload_sha256": payload_sha256,
    }
    if receipt is not None:
        conflicts = [field for field, value in expected.items()
                     if str(getattr(receipt, field) or "") != str(value)]
        if conflicts:
            raise HTTPException(
                409, "YunExpress booking receipt conflicts with existing evidence")
        return receipt

    receipt = ErpYunExpressBookingReceipt(
        tenant_id=tenant_id, saga_id=saga_id, **expected,
        provider_accepted_at=provider_accepted_at,
        status="accepted",
    )
    db.add(receipt)
    await db.flush()
    return receipt


def _booking_summary(items: list[ErpFulfillmentItem]) -> dict[str, int | str]:
    """Summarize label evidence by order, never merely by batch state.

    A fulfillment item can represent a line-level split, while YunExpress
    creates one waybill per Order.  Count the order state so the operations UI
    cannot mistake two booked lines of one order for two booked parcels.
    """
    order_line_states: dict[str, list[str]] = {}
    for item in items:
        order_id = str(item.order_id or "")
        state = "pending"
        if item.status == "booked" and str(item.tracking_no or "").strip():
            state = "succeeded"
        elif item.status == "booking_failed":
            state = "failed"
        # A malformed ``booked`` line with no provider tracking must never be
        # presented as a successful label.  It is an operator-visible failure
        # and blocks handover in the same way as a provider error.
        elif item.status == "booked":
            state = "failed"

        order_line_states.setdefault(order_id, []).append(state)

    order_states: dict[str, str] = {}
    for order_id, line_states in order_line_states.items():
        # Any failed line makes a split Order non-handoverable.  An Order is
        # successful only when *every* batch line is backed by the same
        # booking transition; mixed success/pending lines remain pending and
        # make the batch partial.
        if "failed" in line_states:
            order_states[order_id] = "failed"
        elif all(state == "succeeded" for state in line_states):
            order_states[order_id] = "succeeded"
        else:
            order_states[order_id] = "pending"

    booked = sum(state == "succeeded" for state in order_states.values())
    failed = sum(state == "failed" for state in order_states.values())
    pending = max(0, len(order_states) - booked - failed)
    if booked and (failed or pending):
        status = "partial"
    elif booked:
        status = "succeeded"
    elif failed:
        status = "failed"
    else:
        status = "pending"
    return {
        "booking_status": status,
        "booked": booked,
        "failed": failed,
        "pending": pending,
    }


def _booking_batch_status(summary: dict[str, int | str]) -> str | None:
    """Map an order-level booking summary to a non-shipment batch state."""
    status = str(summary["booking_status"])
    if status == "succeeded":
        return "booked"
    if status == "partial":
        return "booking_partial"
    if status == "failed":
        return "booking_failed"
    return None


async def _claim_booking_provider_lease(
        db, *, tenant_id: str, saga_id: str) -> tuple[ErpFulfillmentSaga, bool]:
    """Claim the short provider-write lease or retain a read-only recovery path.

    The lease prevents two HTTP retries from both issuing ``create_order``.
    It never suppresses recovery: a caller that did not get the lease may
    still query YunExpress by the stable customer order number and persist a
    waybill the original request created before it crashed.
    """
    saga = await db.scalar(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.tenant_id == tenant_id,
        ErpFulfillmentSaga.id == saga_id,
    ).with_for_update())
    if saga is None:
        raise HTTPException(409, "YunExpress booking intent disappeared")
    if saga.status in _BOOKING_CANCEL_STATES:
        await db.commit()
        raise HTTPException(
            409, "batch cancellation is in progress; waybill state retained")
    if saga.tracking_no.strip():
        # The caller still validates/persists the immutable receipt and UI
        # state below, but may not issue another remote create.
        await db.commit()
        return saga, False

    now = datetime.utcnow()
    locked_at = saga.locked_at
    if locked_at is not None and locked_at > now - _BOOKING_PROVIDER_LEASE:
        # Release the row lock before the read-only provider lookup.  The
        # current owner keeps the durable lease; this caller can only recover.
        await db.commit()
        return saga, False

    saga.status = "booking"
    saga.locked_at = now
    saga.last_error = ""
    await db.commit()
    return saga, True


async def _locked_batch_items(db, *, tenant_id: str,
                              batch_id: str) -> list[ErpFulfillmentItem]:
    """Lock the full batch before deriving a booking state."""
    return (await db.scalars(select(ErpFulfillmentItem).where(
        ErpFulfillmentItem.tenant_id == tenant_id,
        ErpFulfillmentItem.batch_id == batch_id,
    ).with_for_update())).all()


async def _persist_booking_success(
        db, *, auth, batch_id: str, saga_id: str, order_id: str,
        service_code: str, customer_order_no: str, destination_country: str,
        tracking_no: str, payload_sha256: str,
        provider_accepted_at: datetime) -> dict[str, int | str]:
    """Atomically publish a provider-issued label to the ERP work queue.

    Receipt, saga and fulfillment rows commit together *per order*.  A later
    provider failure can therefore never hide an already-created label behind
    a still-draft batch.  The lock order (batch, saga, items) matches batch
    cancellation and avoids a booking/cancel deadlock.
    """
    tenant_id = auth.tenant_id
    batch = await db.scalar(select(ErpFulfillmentBatch).where(
        ErpFulfillmentBatch.tenant_id == tenant_id,
        ErpFulfillmentBatch.id == batch_id,
    ).with_for_update())
    if batch is None:
        raise HTTPException(409, "batch was removed during booking")
    if batch.status in {"processing", "partial", "shipped"}:
        raise HTTPException(409, "shipment processing has already started")

    saga = await db.scalar(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.tenant_id == tenant_id,
        ErpFulfillmentSaga.id == saga_id,
    ).with_for_update())
    if saga is None:
        raise HTTPException(409, "YunExpress booking intent disappeared")
    existing_tracking = saga.tracking_no.strip()
    if existing_tracking and existing_tracking != tracking_no:
        raise HTTPException(
            409, "YunExpress booking tracking conflicts with existing evidence")

    if (batch.status in _BOOKING_CANCEL_STATES
            or saga.status in _BOOKING_CANCEL_STATES):
        # Cancellation may win the race after YunExpress accepted the create.
        # Preserve the immutable tracking evidence before reporting the 409;
        # the cancelling path owns the final batch/item state and will void
        # the remote label by its stable order reference.  Dropping this
        # evidence would recreate the exact invisible-label audit gap.
        await _record_booking_receipt(
            db, tenant_id=tenant_id, batch_id=batch_id, saga_id=saga.id,
            order_id=order_id, service_code=service_code,
            customer_order_no=customer_order_no,
            destination_country=destination_country, tracking_no=tracking_no,
            payload_sha256=payload_sha256,
            provider_accepted_at=provider_accepted_at)
        saga.tracking_no = tracking_no
        saga.locked_at = None
        await db.commit()
        raise HTTPException(
            409, "batch cancellation is in progress; waybill state retained")

    all_items = await _locked_batch_items(
        db, tenant_id=tenant_id, batch_id=batch_id)
    order_items = [item for item in all_items if item.order_id == order_id]
    if not order_items:
        raise HTTPException(
            409, "batch items changed during booking; waybill state retained")
    if any(item.status not in _BOOKABLE_ITEM_STATUSES for item in order_items):
        raise HTTPException(
            409, "batch items changed during booking; waybill state retained")
    # Any handover state in the full batch is a terminal boundary for this
    # booking request.  Do not graft a late label onto a partial shipment.
    if any(item.status in {"shipping", "shipped"} for item in all_items):
        raise HTTPException(409, "shipment processing has already started")

    await _record_booking_receipt(
        db, tenant_id=tenant_id, batch_id=batch_id, saga_id=saga.id,
        order_id=order_id, service_code=service_code,
        customer_order_no=customer_order_no,
        destination_country=destination_country, tracking_no=tracking_no,
        payload_sha256=payload_sha256,
        provider_accepted_at=provider_accepted_at)
    saga.tracking_no = tracking_no
    saga.status = "booking_succeeded"
    saga.locked_at = None
    saga.last_error = ""
    for item in order_items:
        current_tracking = str(item.tracking_no or "").strip()
        if current_tracking and current_tracking != tracking_no:
            raise HTTPException(
                409, "YunExpress booking tracking conflicts with batch item")
        item.status = "booked"
        item.tracking_no = tracking_no
        item.shipped_at = None

    summary = _booking_summary(all_items)
    next_status = _booking_batch_status(summary)
    if next_status is None:
        raise HTTPException(409, "YunExpress booking state is not recoverable")
    batch.status = next_status
    batch.updated_at = erp_api._now()
    erp_api.record_audit(
        db, auth, action="fulfillment_batch.yunexpress_booking_persisted",
        entity_type="fulfillment_batch", entity_id=batch_id,
        after={"status": next_status, "provider": "yunexpress",
               "booked": summary["booked"], "failed": summary["failed"],
               "pending": summary["pending"]})
    await db.commit()
    return summary


async def _persist_booking_failure(
        db, *, auth, batch_id: str, saga_id: str,
        order_id: str) -> str:
    """Persist a safe retry/cancel-visible provider failure.

    Return a tracking number if another concurrent request already made the
    booking durable.  The caller then treats that as recovery instead of
    overwriting successful evidence with a late failure.
    """
    tenant_id = auth.tenant_id
    batch = await db.scalar(select(ErpFulfillmentBatch).where(
        ErpFulfillmentBatch.tenant_id == tenant_id,
        ErpFulfillmentBatch.id == batch_id,
    ).with_for_update())
    if batch is None:
        raise HTTPException(409, "batch was removed during booking")
    if batch.status in _BOOKING_CANCEL_STATES:
        raise HTTPException(
            409, "batch cancellation is in progress; waybill state retained")
    if batch.status in {"processing", "partial", "shipped"}:
        raise HTTPException(409, "shipment processing has already started")

    saga = await db.scalar(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.tenant_id == tenant_id,
        ErpFulfillmentSaga.id == saga_id,
    ).with_for_update())
    if saga is None:
        raise HTTPException(409, "YunExpress booking intent disappeared")
    if saga.status in _BOOKING_CANCEL_STATES:
        raise HTTPException(
            409, "batch cancellation is in progress; waybill state retained")
    if saga.tracking_no.strip():
        await db.commit()
        return saga.tracking_no.strip()

    all_items = await _locked_batch_items(
        db, tenant_id=tenant_id, batch_id=batch_id)
    order_items = [item for item in all_items if item.order_id == order_id]
    if not order_items or any(
            item.status not in _BOOKABLE_ITEM_STATUSES for item in order_items):
        raise HTTPException(
            409, "batch items changed during booking; waybill state retained")
    if any(item.status in {"shipping", "shipped"} for item in all_items):
        raise HTTPException(409, "shipment processing has already started")

    saga.status = "booking_failed"
    saga.locked_at = None
    # Provider errors can contain source credentials, recipient data, or raw
    # validation payloads.  Keep only a stable operator-facing category.
    saga.last_error = "YunExpress waybill unavailable"
    for item in order_items:
        item.status = "booking_failed"
        item.tracking_no = ""
        item.shipped_at = None

    summary = _booking_summary(all_items)
    next_status = _booking_batch_status(summary)
    if next_status is None:
        raise HTTPException(409, "YunExpress booking state is not recoverable")
    batch.status = next_status
    batch.updated_at = erp_api._now()
    erp_api.record_audit(
        db, auth, action="fulfillment_batch.yunexpress_booking_failed",
        entity_type="fulfillment_batch", entity_id=batch_id,
        after={"status": next_status, "provider": "yunexpress",
               "booked": summary["booked"], "failed": summary["failed"],
               "pending": summary["pending"]})
    await db.commit()
    return ""


@router.post("/fulfillment/batches/{batch_id}/yunexpress-book")
async def yunexpress_book_batch(
        batch_id: str, body: YunExpressBookIn,
        auth=Depends(erp_api._erp_operator),
        db=Depends(erp_api.get_db_erp)):
    """Create real YunExpress waybills without declaring the order shipped.

    Booking a label and handing a parcel to a carrier are different material
    events.  This endpoint therefore leaves the batch in ``booked`` after a
    real provider waybill is returned.  Operators can inspect/print the label
    or cancel the remote waybill before the explicit ``/ship`` action queues
    inventory movement and Order fulfillment.  Each provider success becomes
    an immediately visible ``booked`` line; if a later delivery fails, the
    batch deliberately remains in ``booking_partial`` rather than hiding the
    existing label behind an all-or-nothing draft state.
    """
    batch = await db.scalar(select(ErpFulfillmentBatch).where(
        ErpFulfillmentBatch.tenant_id == auth.tenant_id,
        ErpFulfillmentBatch.id == batch_id))
    if batch is None:
        raise HTTPException(404, "batch not found")
    rows = (await db.scalars(select(ErpFulfillmentItem).where(
        ErpFulfillmentItem.tenant_id == auth.tenant_id,
        ErpFulfillmentItem.batch_id == batch_id,
        ErpFulfillmentItem.status.in_(tuple(_BOOKABLE_ITEM_STATUSES))))
            ).all()
    if not rows:
        if batch.status == "shipped":
            return {"ok": True, "status": "shipped", "idempotent": True}
        if batch.status in {"processing", "partial"}:
            raise HTTPException(409, "shipment processing has already started")
        raise HTTPException(400, "no pending items")
    all_order_ids = {row.order_id for row in rows}
    selected = set(body.order_ids)
    if selected:
        unknown = selected - all_order_ids
        if unknown:
            raise HTTPException(404, "order not in batch")
        # The existing saga endpoint intentionally processes a whole batch in
        # one transaction.  Refuse a partial selection instead of accidentally
        # sending an empty tracking number for the untouched pending orders.
        if selected != all_order_ids:
            raise HTTPException(409, "YunExpress booking requires the whole batch")
    grouped: dict[str, list] = defaultdict(list)
    for row in rows:
        if not selected or row.order_id in selected:
            grouped[row.order_id].append(row)
    if not grouped:
        raise HTTPException(400, "no selected orders pending")

    # Preflight every delivery before writing a saga or calling a provider
    # mutation.  In particular, YunExpress products are country-specific, so
    # one invalid destination/service must leave the whole batch untouched.
    # The product lookup is request-scoped and intentionally has no global
    # cache: each booking receives a current provider eligibility verdict.
    plans: list[dict] = []
    products_by_country: dict[str, set[str]] = {}
    for order_id, fitems in grouped.items():
        carrier_ref = fitems[0].carrier or batch.carrier
        carrier = await db.scalar(select(ErpCarrier).where(
            ErpCarrier.tenant_id == auth.tenant_id,
            (ErpCarrier.id == carrier_ref) | (ErpCarrier.code == carrier_ref)))
        if carrier is None or _api_type(carrier) != "yunexpress":
            raise HTTPException(409, "batch carrier is not YunExpress")
        config = parse_carrier_config(carrier.config)
        service_code = str(config.get("service_code")
                           or config.get("service_product_code") or "").strip()
        if not service_code:
            raise HTTPException(409, "YunExpress service_code is required")
        detail = await erp_order_client.order_detail(
            order_id, auth.tenant_id, db=db)
        if detail.get("is_test") or config.get("sandbox_only"):
            from MAPstore.services.shop_erp.sandbox_fulfillment import require_sandbox_booking
            require_sandbox_booking(detail, carrier)
        from MAPstore.services.shop_erp.sale_fulfillment import validate_fulfillment_goods
        from MAPstore.services.shop_erp.carrier_routing import goods_profile
        flags = await validate_fulfillment_goods(db, auth.tenant_id, detail, carrier.id)
        if flags:
            profile = goods_profile(config, flags)
            if not profile:
                raise HTTPException(409, "carrier goods declaration mapping is required")
            detail = {**detail, **profile}
        destination_country = await _require_destination_service(
            detail, service_code, products_by_country=products_by_country)
        try:
            declarations = await _authoritative_declarations(
                detail, auth.tenant_id, db=db)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        customer_order_no = str(detail.get("order_no") or order_id).strip()
        if not customer_order_no:
            raise HTTPException(409, "YunExpress customer order number is required")
        plans.append({
            "order_id": order_id,
            "detail": detail,
            "declarations": declarations,
            "service_code": service_code,
            "customer_order_no": customer_order_no,
            "destination_country": destination_country,
            "payload_sha256": _booking_payload_sha256(
                order=detail, items=declarations, service_code=service_code,
                customer_order_number=customer_order_no),
        })

    # Every delivery passed the country and physical-goods preflight.  Existing
    # sagas are the idempotency authority; the provider-write lease below
    # prevents two retries from issuing duplicate creates for the same stable
    # customer order reference.
    tracking: dict[str, str] = {}
    for plan in plans:
        order_id = plan["order_id"]
        detail = plan["detail"]
        declarations = plan["declarations"]
        service_code = plan["service_code"]
        customer_order_no = plan["customer_order_no"]
        destination_country = plan["destination_country"]
        payload_sha256 = plan["payload_sha256"]
        operation_key = f"fulfillment:{batch_id}:{order_id}"
        intent = await _booking_intent(
            db, tenant_id=auth.tenant_id, batch_id=batch_id,
            order_id=order_id, carrier="yunexpress")
        intent, may_create = await _claim_booking_provider_lease(
            db, tenant_id=auth.tenant_id, saga_id=intent.id)
        issued_tracking = intent.tracking_no.strip()
        accepted_at = (getattr(intent, "updated_at", None)
                       or datetime.utcnow())
        try:
            if not issued_tracking:
                # A prior request may have reached YunExpress but crashed
                # before the local intent got its tracking number.  Every
                # retry, including one which did not get the provider-write
                # lease, performs this safe read before it can create again.
                recovered = await recover_yunexpress_waybill(customer_order_no)
                if recovered:
                    issued_tracking = recovered
                elif may_create:
                    issued_tracking = await create_yunexpress_waybill(
                        order=detail, items=declarations,
                        service_code=service_code,
                        idempotency_key=operation_key,
                        customer_order_number=customer_order_no)
                else:
                    raise HTTPException(
                        409, "YunExpress booking is already in progress")
                accepted_at = datetime.utcnow()

            # Provider evidence and the operator-visible item/batch state
            # commit in one transaction.  Do this per order, not only after
            # the whole batch, so a later provider failure cannot conceal an
            # already-issued label.
            await _persist_booking_success(
                db, auth=auth, batch_id=batch_id, saga_id=intent.id,
                order_id=order_id, service_code=service_code,
                customer_order_no=customer_order_no,
                destination_country=destination_country,
                tracking_no=issued_tracking, payload_sha256=payload_sha256,
                provider_accepted_at=accepted_at)
            tracking[order_id] = issued_tracking
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        except IntegrityError as exc:
            # A unique receipt conflict is a safety stop, not a reason to
            # overwrite prior evidence.  Roll back this local transaction so
            # the next recovery can read the winning immutable receipt.
            await db.rollback()
            raise HTTPException(
                409, "YunExpress booking receipt conflicts with existing evidence") from exc
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 - no provider detail in API
            durable_tracking = await _persist_booking_failure(
                db, auth=auth, batch_id=batch_id, saga_id=intent.id,
                order_id=order_id)
            if durable_tracking:
                # A concurrent retry recovered the waybill while this request
                # was waiting on the provider.  Preserve the winning evidence
                # rather than turning it back into a failure.
                await _persist_booking_success(
                    db, auth=auth, batch_id=batch_id, saga_id=intent.id,
                    order_id=order_id, service_code=service_code,
                    customer_order_no=customer_order_no,
                    destination_country=destination_country,
                    tracking_no=durable_tracking,
                    payload_sha256=payload_sha256,
                    provider_accepted_at=datetime.utcnow())
                tracking[order_id] = durable_tracking
                continue
            if tracking:
                raise HTTPException(
                    503, "YunExpress booking partially failed; issued labels remain visible") from exc
            raise HTTPException(
                503, "YunExpress waybill unavailable; booking failure retained for recovery") from exc
    return {"ok": True, "status": "booked", "booked": len(tracking),
            "queued": 0, "provider": "yunexpress",
            "tracking_numbers": {
                order_id: tracking_no for order_id, tracking_no in tracking.items()
                if tracking_no
            }}
