"""Strict E2 membership and E3 B2B routes for the ERP service.

These routers intentionally use the existing public paths so clients do not
need a migration.  ``main.py`` mounts them in place of the legacy E2/E3
facade; notification/APAC routes remain owned by that facade.
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from MAPstore.runtime.auth import AuthContext, require_role
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ERP
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.backend.domain.e3_b2b import B2bQuoteLine
from MAPstore.services.shop_erp import membership_b2b as service
from MAPstore.services.shop_erp.audit import record_audit


get_db = get_db_for(ERP)
_membership_read = require_role("owner", "admin", "operator", "manager",
                                "support", "finance")
_financial_admin = require_role("owner", "admin", "finance")
_customer_admin = require_role("owner", "admin", "manager")
_b2b_admin = require_role("owner", "admin", "operator", "manager", "finance")


def _dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(422, "invalid datetime") from exc


def _service_error(exc: ValueError) -> HTTPException:
    return HTTPException(409, str(exc))


async def _require_catalog_item(*, tenant_id: str, product_id: str,
                                variant_id: str = "", db=None) -> None:
    """Validate weak ERP references against the Catalog owner before writes."""
    client = CatalogClient()
    try:
        product = await client.product(
            tenant_id=tenant_id, product_id=product_id, db=db)
        if product is None:
            raise HTTPException(404, "catalog product not found")
        if variant_id:
            variants = await client.variants(
                tenant_id=tenant_id, product_ids=[product_id],
                include_inactive=True, db=db)
            found = any(str(row.get("id") or row.get("variant_id") or "") ==
                        variant_id and str(row.get("product_id") or "") == product_id
                        for row in variants if isinstance(row, dict))
            if not found:
                raise HTTPException(404, "catalog variant not found")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(503, "catalog authority unavailable") from exc


# ---------------- E2 · membership ----------------
customers_router = APIRouter(prefix="/v1/erp/customers",
                              tags=["shop-erp-membership"])


class PointsIn(BaseModel):
    contact_id: str = Field(min_length=1, max_length=36)
    delta: int = Field(ge=-100_000_000, le=100_000_000)
    reason: str = Field(default="", max_length=64)
    ref_id: str = Field(default="", max_length=64)
    idempotency_key: str = Field(min_length=1, max_length=128)


class CreditIn(BaseModel):
    contact_id: str = Field(min_length=1, max_length=36)
    amount_cents: int = Field(ge=-100_000_000, le=100_000_000)
    reason: str = Field(default="", max_length=64)
    ref_id: str = Field(default="", max_length=64)
    idempotency_key: str = Field(min_length=1, max_length=128)


class SubscriptionIn(BaseModel):
    contact_id: str = Field(min_length=1, max_length=36)
    product_id: str = Field(min_length=1, max_length=36)
    variant_id: str = Field(default="", max_length=36)
    quantity: int = Field(default=1, gt=0)
    interval: str = Field(default="month", max_length=16)
    next_billing_at: str | None = None


class SubscriptionTransitionIn(BaseModel):
    action: str = Field(pattern="^(pause|resume|cancel|expire|bill)$")
    # Required by the billing service for the bill action; other transitions
    # keep the field optional for source compatibility.
    idempotency_key: str = Field(default="", max_length=128)


@customers_router.get("/profiles/{contact_id}")
async def profile(contact_id: str, auth: AuthContext = Depends(_membership_read),
                  db=Depends(get_db)):
    row = await service.get_profile(
        db, tenant_id=auth.tenant_id, contact_id=contact_id)
    if row is None:
        raise HTTPException(404, "customer profile not found")
    return {
        "profile_id": row.id,
        "tenant_id": row.tenant_id,
        "contact_id": row.contact_id,
        "user_id": row.user_id,
        "tier": row.tier,
        "points_balance": row.points_balance,
        "store_credit_cents": row.store_credit_cents,
        "subscribed": row.subscribed,
    }


@customers_router.post("/points")
async def points(req: PointsIn, auth: AuthContext = Depends(_financial_admin),
                 db=Depends(get_db)):
    try:
        row = await service.adjust_points(
            db, tenant_id=auth.tenant_id, contact_id=req.contact_id,
            delta=req.delta, reason=req.reason, ref_id=req.ref_id,
            idempotency_key=req.idempotency_key)
    except ValueError as exc:
        raise _service_error(exc) from exc
    record_audit(
        db, auth, action="customer.points.adjusted",
        entity_type="customer_profiles", entity_id=row.id,
        after={"delta": req.delta, "balance": row.points_balance,
               "reason": req.reason, "ref_id": req.ref_id})
    await db.commit()
    return {"profile_id": row.id, "points_balance": row.points_balance}


@customers_router.post("/store-credit")
async def store_credit(req: CreditIn, auth: AuthContext = Depends(_financial_admin),
                       db=Depends(get_db)):
    try:
        row = await service.adjust_store_credit(
            db, tenant_id=auth.tenant_id, contact_id=req.contact_id,
            amount_cents=req.amount_cents, reason=req.reason,
            ref_id=req.ref_id, idempotency_key=req.idempotency_key)
    except ValueError as exc:
        raise _service_error(exc) from exc
    record_audit(
        db, auth, action="customer.store_credit.adjusted",
        entity_type="customer_profiles", entity_id=row.id,
        after={"amount_cents": req.amount_cents,
               "balance_cents": row.store_credit_cents,
               "reason": req.reason, "ref_id": req.ref_id})
    await db.commit()
    return {"profile_id": row.id, "store_credit_cents": row.store_credit_cents}


@customers_router.post("/subscriptions")
async def create_subscription(req: SubscriptionIn,
                              auth: AuthContext = Depends(_customer_admin),
                              db=Depends(get_db)):
    await _require_catalog_item(
        tenant_id=auth.tenant_id, product_id=req.product_id,
        variant_id=req.variant_id, db=db)
    try:
        row = await service.create_subscription(
            db, tenant_id=auth.tenant_id, contact_id=req.contact_id,
            product_id=req.product_id, variant_id=req.variant_id,
            quantity=req.quantity, interval=req.interval,
            next_billing_at=_dt(req.next_billing_at))
    except ValueError as exc:
        raise _service_error(exc) from exc
    record_audit(
        db, auth, action="customer.subscription.created",
        entity_type="customer_subscriptions", entity_id=row.id,
        after={"product_id": row.product_id, "variant_id": row.variant_id,
               "quantity": row.quantity, "interval": row.interval,
               "status": row.status})
    await db.commit()
    return {
        "subscription_id": row.id,
        "status": row.status,
        "next_billing_at": (row.next_billing_at.isoformat()
                             if row.next_billing_at else None),
    }


@customers_router.get("/subscriptions/due")
async def due_subscriptions(at: str | None = Query(default=None),
                            limit: int = Query(default=200, ge=1, le=500),
                            auth: AuthContext = Depends(_membership_read),
                            db=Depends(get_db)):
    try:
        rows = await service.list_due_subscriptions(
            db, tenant_id=auth.tenant_id, at=_dt(at), limit=limit)
    except ValueError as exc:
        raise _service_error(exc) from exc
    return {
        "subscriptions": [{
            "subscription_id": row.id,
            "product_id": row.product_id,
            "variant_id": row.variant_id,
            "quantity": row.quantity,
            "interval": row.interval,
            "status": row.status,
            "next_billing_at": row.next_billing_at.isoformat()
            if row.next_billing_at else None,
        } for row in rows],
        # This endpoint is a schedule read; an external billing authority must
        # acknowledge a charge before any billing timestamp is advanced.
        "billing_attempted": False,
    }


@customers_router.post("/subscriptions/{subscription_id}/transition")
async def transition_subscription(
        subscription_id: str, req: SubscriptionTransitionIn,
        auth: AuthContext = Depends(_customer_admin), db=Depends(get_db)):
    try:
        if req.action == "bill":
            result = await service.bill_subscription(
                db, subscription_id=subscription_id,
                idempotency_key=req.idempotency_key,
                tenant_id=auth.tenant_id)
        else:
            row = await service.transition_subscription(
                db, subscription_id=subscription_id, action=req.action,
                tenant_id=auth.tenant_id)
    except service.BillingAuthorityUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise _service_error(exc) from exc
    if req.action == "bill":
        record_audit(
            db, auth, action="customer.subscription.billed",
            entity_type="subscription_billing_receipts",
            entity_id=result["billing_receipt_id"],
            after={"subscription_id": subscription_id,
                   "billing_period_key": result["billing_period_key"],
                   "order_id": result["order_id"],
                   "status": result["status"],
                   "deduplicated": result.get("deduplicated", False)})
        await db.commit()
        return result
    record_audit(
        db, auth, action="customer.subscription.transitioned",
        entity_type="customer_subscriptions", entity_id=row.id,
        after={"action": req.action, "status": row.status})
    await db.commit()
    return {"subscription_id": row.id, "status": row.status}


# ---------------- E3 · B2B ----------------
b2b_router = APIRouter(prefix="/v1/erp/b2b",
                       tags=["shop-erp-b2b"])


class TierIn(BaseModel):
    product_id: str = Field(min_length=1, max_length=36)
    variant_id: str = Field(default="", max_length=36)
    name: str = Field(default="", max_length=64)
    min_qty: int = Field(gt=0)
    unit_price_cents: int = Field(ge=0)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    active: bool = True


class QuoteLineIn(BaseModel):
    product_id: str = Field(min_length=1, max_length=36)
    variant_id: str = Field(default="", max_length=36)
    qty: int = Field(gt=0)
    unit_price_cents: int = Field(default=0, ge=0)


class QuoteIn(BaseModel):
    contact_id: str = Field(min_length=1, max_length=36)
    lines: list[QuoteLineIn] = Field(min_length=1)
    currency: str = Field(default="USD", min_length=3, max_length=3)
    credit_terms_days: int = Field(default=0, ge=0, le=365)
    moq: int = Field(default=1, gt=0)
    discount_cents: int = Field(default=0, ge=0)
    tax_cents: int = Field(default=0, ge=0)
    requested_by: str = Field(default="", max_length=36)
    notes: str = Field(default="", max_length=65_535)
    expires_at: str | None = None


@b2b_router.put("/price-tiers")
async def put_tier(req: TierIn, auth: AuthContext = Depends(_b2b_admin),
                   db=Depends(get_db)):
    await _require_catalog_item(
        tenant_id=auth.tenant_id, product_id=req.product_id,
        variant_id=req.variant_id, db=db)
    try:
        row = await service.upsert_price_tier(
            db, tenant_id=auth.tenant_id, product_id=req.product_id,
            variant_id=req.variant_id, name=req.name, min_qty=req.min_qty,
            unit_price_cents=req.unit_price_cents, currency=req.currency,
            active=req.active)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    record_audit(
        db, auth, action="b2b.price_tier.updated",
        entity_type="b2b_price_tiers", entity_id=row.id,
        after={"product_id": row.product_id, "variant_id": row.variant_id,
               "min_qty": row.min_qty,
               "unit_price_cents": row.unit_price_cents,
               "currency": row.currency, "active": row.active})
    await db.commit()
    return {"id": row.id, "min_qty": row.min_qty,
            "unit_price_cents": row.unit_price_cents,
            "currency": row.currency}


@b2b_router.post("/quotes")
async def create_quote(req: QuoteIn, auth: AuthContext = Depends(_b2b_admin),
                       db=Depends(get_db)):
    for product_id, variant_id in dict.fromkeys(
            (line.product_id, line.variant_id) for line in req.lines):
        await _require_catalog_item(
            tenant_id=auth.tenant_id, product_id=product_id,
            variant_id=variant_id, db=db)
    try:
        row = await service.create_quote(
            db, tenant_id=auth.tenant_id, contact_id=req.contact_id,
            lines=[line.model_dump() for line in req.lines],
            currency=req.currency, credit_terms_days=req.credit_terms_days,
            moq=req.moq, requested_by=req.requested_by, notes=req.notes,
            expires_at=_dt(req.expires_at),
            discount_cents=req.discount_cents, tax_cents=req.tax_cents)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    record_audit(
        db, auth, action="b2b.quote.created",
        entity_type="b2b_quote_requests", entity_id=row.id,
        after={"quote_no": row.quote_no, "status": row.status,
               "currency": row.currency, "total_cents": row.total_cents})
    await db.commit()
    return {
        "quote_id": row.id,
        "quote_no": row.quote_no,
        "status": row.status,
        "subtotal_cents": row.subtotal_cents,
        "discount_cents": row.discount_cents,
        "tax_cents": row.tax_cents,
        "total_cents": row.total_cents,
    }


@b2b_router.get("/quotes/{quote_id}")
async def quote_detail(quote_id: str, auth: AuthContext = Depends(_b2b_admin),
                       db=Depends(get_db)):
    row = await service.get_quote(
        db, tenant_id=auth.tenant_id, quote_id=quote_id)
    if row is None:
        raise HTTPException(404, "quote not found")
    lines = list((await db.scalars(select(B2bQuoteLine).where(
        B2bQuoteLine.tenant_id == auth.tenant_id,
        B2bQuoteLine.quote_id == row.id).order_by(B2bQuoteLine.id))).all())
    return {
        "quote_id": row.id,
        "quote_no": row.quote_no,
        "status": row.status,
        "currency": row.currency,
        "subtotal_cents": row.subtotal_cents,
        "discount_cents": row.discount_cents,
        "tax_cents": row.tax_cents,
        "total_cents": row.total_cents,
        "lines": [{
            "product_id": line.product_id,
            "variant_id": line.variant_id,
            "qty": line.qty,
            "unit_price_cents": line.unit_price_cents,
            "line_total_cents": line.line_total_cents,
        } for line in lines],
    }


@b2b_router.post("/quotes/expire")
async def expire_quotes(auth: AuthContext = Depends(_b2b_admin),
                        db=Depends(get_db)):
    try:
        count = await service.expire_quotes(db, tenant_id=auth.tenant_id)
    except ValueError as exc:
        raise _service_error(exc) from exc
    if count:
        record_audit(db, auth, action="b2b.quotes.expired",
                     entity_type="b2b_quote_requests",
                     after={"expired_count": count})
    await db.commit()
    return {"expired": count}


@b2b_router.post("/quotes/{quote_id}/submit")
async def submit_quote(quote_id: str, auth: AuthContext = Depends(_b2b_admin),
                       db=Depends(get_db)):
    try:
        row = await service.submit_quote(
            db, tenant_id=auth.tenant_id, quote_id=quote_id)
    except ValueError as exc:
        raise _service_error(exc) from exc
    record_audit(db, auth, action="b2b.quote.submitted",
                 entity_type="b2b_quote_requests", entity_id=row.id,
                 after={"status": row.status})
    await db.commit()
    return {"status": row.status}


@b2b_router.post("/quotes/{quote_id}/approve")
async def approve_quote(quote_id: str, auth: AuthContext = Depends(_b2b_admin),
                        db=Depends(get_db)):
    try:
        row = await service.approve_quote(
            db, tenant_id=auth.tenant_id, quote_id=quote_id,
            approved_by=auth.user_id)
    except ValueError as exc:
        raise _service_error(exc) from exc
    record_audit(db, auth, action="b2b.quote.approved",
                 entity_type="b2b_quote_requests", entity_id=row.id,
                 after={"status": row.status, "approved_by": row.approved_by})
    await db.commit()
    return {"status": row.status, "approved_by": row.approved_by,
            "approved_at": row.approved_at.isoformat()
            if row.approved_at else None}


@b2b_router.post("/quotes/{quote_id}/decline")
async def decline_quote(quote_id: str, auth: AuthContext = Depends(_b2b_admin),
                        db=Depends(get_db)):
    try:
        row = await service.reject_quote(
            db, tenant_id=auth.tenant_id, quote_id=quote_id)
    except ValueError as exc:
        raise _service_error(exc) from exc
    record_audit(db, auth, action="b2b.quote.rejected",
                 entity_type="b2b_quote_requests", entity_id=row.id,
                 after={"status": row.status})
    await db.commit()
    return {"status": row.status}


@b2b_router.post("/quotes/{quote_id}/cancel")
async def cancel_quote(quote_id: str, auth: AuthContext = Depends(_b2b_admin),
                       db=Depends(get_db)):
    try:
        row = await service.cancel_quote(
            db, tenant_id=auth.tenant_id, quote_id=quote_id)
    except ValueError as exc:
        raise _service_error(exc) from exc
    record_audit(db, auth, action="b2b.quote.cancelled",
                 entity_type="b2b_quote_requests", entity_id=row.id,
                 after={"status": row.status})
    await db.commit()
    return {"status": row.status}


@b2b_router.post("/quotes/{quote_id}/handoff")
async def handoff_quote(
        quote_id: str,
        idempotency_key: str = Header(
            ..., alias="Idempotency-Key", min_length=1, max_length=128),
        auth: AuthContext = Depends(_b2b_admin),
        db=Depends(get_db)):
    try:
        result = await service.handoff_quote_to_order(
            db, tenant_id=auth.tenant_id, quote_id=quote_id,
            idempotency_key=idempotency_key)
    except service.QuoteOrderHandoffUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    except ValueError as exc:
        raise _service_error(exc) from exc
    record_audit(
        db, auth, action="b2b.quote.handed_off",
        entity_type="b2b_quote_requests", entity_id=quote_id,
        after={"order_id": result["order_id"],
               "status": result.get("status", "pending_payment"),
               "deduplicated": bool(result.get("deduplicated", False))})
    await db.commit()
    return result
