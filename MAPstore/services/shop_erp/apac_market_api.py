"""二期批次 E · 亚太市场 HTTP 薄封装。

ERP-owned APAC tables use the ERP session. Payment methods and tax rules are
ORDER-owned; the ERP facade reaches them through ErpOrderClient RPC/DTO rather
than sharing the ORDER session.
"""
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ERP
from MAPstore.services.shop_erp import apac_market as apac

get_db_support = get_db_for(ERP)
get_db_catalog = get_db_for(ERP)
get_db_order = get_db_for(ERP)

_erp_admin = require_role("owner", "admin", "operator", "manager", "support",
                          "finance")


def _dt(value):
    if not value:
        return None
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(
        tzinfo=None)


# ---------------- E1 · 通知 ----------------
notifications_router = APIRouter(prefix="/v1/erp/notifications",
                                 tags=["shop-erp-apac-notifications"])


class ProviderIn(BaseModel):
    code: str = Field(min_length=1, max_length=64)
    channel: str = Field(min_length=1, max_length=24)
    display_name: str = ""
    enabled: bool = True
    config: dict = Field(default_factory=dict)
    secret: str = Field(default="", max_length=256)
    secret_ciphertext: str = ""
    secret_masked: str = ""


class PreferenceIn(BaseModel):
    user_id: str = Field(min_length=1, max_length=36)
    channel: str = Field(min_length=1, max_length=24)
    enabled: bool = True
    contact_id: str = ""
    preferences: dict = Field(default_factory=dict)


class NotificationIn(BaseModel):
    user_id: str = ""
    contact_id: str = ""
    recipient: str = ""
    subject: str = ""
    body: str = ""
    idempotency_key: str = ""
    payload: dict = Field(default_factory=dict)


@notifications_router.post("/providers")
async def add_provider(req: ProviderIn,
                       auth: AuthContext = Depends(_erp_admin),
                       db=Depends(get_db_support)):
    try:
        row = await apac.register_provider(
            db, tenant_id=auth.tenant_id, code=req.code, channel=req.channel,
            display_name=req.display_name, enabled=req.enabled,
            config=req.config, secret_ciphertext=req.secret_ciphertext,
            secret=req.secret, secret_masked=req.secret_masked)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await db.commit()
    return {"ok": True, "id": row.id, "channel": row.channel}


@notifications_router.put("/preferences")
async def put_preference(req: PreferenceIn,
                         auth: AuthContext = Depends(_erp_admin),
                         db=Depends(get_db_support)):
    try:
        row = await apac.set_preference(
            db, tenant_id=auth.tenant_id, user_id=req.user_id,
            channel=req.channel, enabled=req.enabled,
            contact_id=req.contact_id, preferences=req.preferences)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await db.commit()
    return {"ok": True, "id": row.id, "enabled": row.enabled}


@notifications_router.post("/messages")
async def enqueue_message(req: NotificationIn,
                          auth: AuthContext = Depends(_erp_admin),
                          db=Depends(get_db_support)):
    rows = await apac.enqueue_notification(
        db, tenant_id=auth.tenant_id, user_id=req.user_id,
        contact_id=req.contact_id, recipient=req.recipient,
        subject=req.subject, body=req.body,
        idempotency_key=req.idempotency_key, payload=req.payload)
    await db.commit()
    return {"ok": True, "messages": [{"id": m.id, "channel": m.channel}
                                     for m in rows]}


@notifications_router.post("/dispatch")
async def dispatch(auth: AuthContext = Depends(_erp_admin),
                   db=Depends(get_db_support)):
    handled = await apac.dispatch_pending(db)
    await db.commit()
    return {"handled": handled}


# ---------------- E2 · 会员 ----------------
customers_router = APIRouter(prefix="/v1/erp/customers",
                             tags=["shop-erp-apac-customers"])


class PointsIn(BaseModel):
    contact_id: str = Field(min_length=1, max_length=36)
    delta: int = Field(ge=-100_000_000, le=100_000_000)
    reason: str = ""
    ref_id: str = ""
    idempotency_key: str = Field(min_length=1, max_length=128)


class CreditIn(BaseModel):
    contact_id: str = Field(min_length=1, max_length=36)
    amount_cents: int = Field(ge=-100_000_000, le=100_000_000)
    reason: str = ""
    ref_id: str = ""
    idempotency_key: str = Field(min_length=1, max_length=128)


class SubscriptionIn(BaseModel):
    contact_id: str = Field(min_length=1, max_length=36)
    product_id: str = Field(min_length=1, max_length=36)
    variant_id: str = ""
    quantity: int = Field(gt=0)
    interval: str = "month"
    next_billing_at: str | None = None


class SubscriptionTransitionIn(BaseModel):
    action: str = Field(pattern="^(pause|resume|cancel|expire|bill)$")


@customers_router.post("/points")
async def points(req: PointsIn, auth: AuthContext = Depends(_erp_admin),
                 db=Depends(get_db_catalog)):
    try:
        row = await apac.adjust_points(
            db, tenant_id=auth.tenant_id, contact_id=req.contact_id,
            delta=req.delta, reason=req.reason, ref_id=req.ref_id,
            idempotency_key=req.idempotency_key)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await db.commit()
    return {"profile_id": row.id, "points_balance": row.points_balance}


@customers_router.post("/store-credit")
async def store_credit(req: CreditIn, auth: AuthContext = Depends(_erp_admin),
                       db=Depends(get_db_catalog)):
    try:
        row = await apac.adjust_store_credit(
            db, tenant_id=auth.tenant_id, contact_id=req.contact_id,
            amount_cents=req.amount_cents, reason=req.reason,
            ref_id=req.ref_id, idempotency_key=req.idempotency_key)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await db.commit()
    return {"profile_id": row.id, "store_credit_cents": row.store_credit_cents}


@customers_router.post("/subscriptions")
async def create_sub(req: SubscriptionIn,
                     auth: AuthContext = Depends(_erp_admin),
                     db=Depends(get_db_catalog)):
    row = await apac.create_subscription(
        db, tenant_id=auth.tenant_id, contact_id=req.contact_id,
        product_id=req.product_id, variant_id=req.variant_id,
        quantity=req.quantity, interval=req.interval,
        next_billing_at=_dt(req.next_billing_at))
    await db.commit()
    return {"subscription_id": row.id, "status": row.status}


@customers_router.post("/subscriptions/{subscription_id}/transition")
async def transition_sub(subscription_id: str, req: SubscriptionTransitionIn,
                         auth: AuthContext = Depends(_erp_admin),
                         db=Depends(get_db_catalog)):
    try:
        row = await apac.transition_subscription(
            db, subscription_id=subscription_id, action=req.action,
            tenant_id=auth.tenant_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await db.commit()
    return {"subscription_id": row.id, "status": row.status}


# ---------------- E3 · B2B ----------------
b2b_router = APIRouter(prefix="/v1/erp/b2b", tags=["shop-erp-apac-b2b"])


class TierIn(BaseModel):
    product_id: str = ""
    variant_id: str = ""
    name: str = ""
    min_qty: int = Field(gt=0)
    unit_price_cents: int = Field(ge=0)
    currency: str = "USD"
    active: bool = True


class QuoteLineIn(BaseModel):
    product_id: str = Field(min_length=1, max_length=36)
    variant_id: str = ""
    qty: int = Field(gt=0)
    unit_price_cents: int = 0


class QuoteIn(BaseModel):
    contact_id: str = Field(min_length=1, max_length=36)
    lines: list[QuoteLineIn] = Field(min_length=1)
    currency: str = "USD"
    credit_terms_days: int = Field(ge=0, le=365)
    moq: int = Field(gt=0)
    requested_by: str = ""
    notes: str = ""
    expires_at: str | None = None


@b2b_router.put("/price-tiers")
async def put_tier(req: TierIn, auth: AuthContext = Depends(_erp_admin),
                   db=Depends(get_db_catalog)):
    try:
        row = await apac.upsert_price_tier(
            db, tenant_id=auth.tenant_id, product_id=req.product_id,
            variant_id=req.variant_id, name=req.name, min_qty=req.min_qty,
            unit_price_cents=req.unit_price_cents, currency=req.currency,
            active=req.active)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await db.commit()
    return {"id": row.id, "min_qty": row.min_qty,
            "unit_price_cents": row.unit_price_cents}


@b2b_router.post("/quotes")
async def create_quote(req: QuoteIn, auth: AuthContext = Depends(_erp_admin),
                       db=Depends(get_db_catalog)):
    try:
        row = await apac.create_quote(
            db, tenant_id=auth.tenant_id, contact_id=req.contact_id,
            lines=[line.model_dump() for line in req.lines],
            currency=req.currency, credit_terms_days=req.credit_terms_days,
            moq=req.moq, requested_by=req.requested_by, notes=req.notes,
            expires_at=_dt(req.expires_at))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await db.commit()
    return {"quote_id": row.id, "quote_no": row.quote_no,
            "total_cents": row.total_cents}


@b2b_router.post("/quotes/{quote_id}/submit")
async def submit_quote(quote_id: str, auth: AuthContext = Depends(_erp_admin),
                       db=Depends(get_db_catalog)):
    try:
        row = await apac.submit_quote(db, quote_id=quote_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await db.commit()
    return {"status": row.status}


@b2b_router.post("/quotes/{quote_id}/approve")
async def approve_quote(quote_id: str, auth: AuthContext = Depends(_erp_admin),
                        db=Depends(get_db_catalog)):
    try:
        row = await apac.approve_quote(db, quote_id=quote_id,
                                       approved_by=auth.user_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await db.commit()
    return {"status": row.status}


@b2b_router.post("/quotes/{quote_id}/decline")
async def decline_quote(quote_id: str, auth: AuthContext = Depends(_erp_admin),
                        db=Depends(get_db_catalog)):
    try:
        row = await apac.decline_quote(db, quote_id=quote_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    await db.commit()
    return {"status": row.status}


@b2b_router.post("/quotes/expire")
async def expire_quotes(auth: AuthContext = Depends(_erp_admin),
                        db=Depends(get_db_catalog)):
    count = await apac.expire_quotes(db, tenant_id=auth.tenant_id)
    await db.commit()
    return {"expired": count}


# ---------------- E4 · 支付 / 税务 / 承运商 ----------------
payments_router = APIRouter(prefix="/v1/erp/apac/payments",
                            tags=["shop-erp-apac-payments"])
tax_router = APIRouter(prefix="/v1/erp/apac/taxes",
                       tags=["shop-erp-apac-taxes"])
carriers_router = APIRouter(prefix="/v1/erp/apac/carriers",
                             tags=["shop-erp-apac-carriers"])


class PaymentMethodIn(BaseModel):
    code: str = Field(min_length=1, max_length=32)
    display_name: str = ""
    kind: str = "wallet"
    countries: list[str] = Field(default_factory=list)
    currencies: list[str] = Field(default_factory=list)
    cod: bool = False
    enabled: bool = True
    config: dict = Field(default_factory=dict)


class TaxRuleIn(BaseModel):
    country: str = Field(min_length=2, max_length=2)
    regime: str = Field(min_length=1, max_length=16)
    rate_bps: int = Field(ge=0, le=10_000)
    de_minimis_cents: int = Field(default=0, ge=0)
    registration_threshold_cents: int = Field(default=0, ge=0)
    reverse_charge: bool = False
    invoice_required: bool = False
    active: bool = True
    notes: str = Field(default="", max_length=255)
    effective_from: str | None = None
    effective_to: str | None = None


class CarrierRouteIn(BaseModel):
    country: str = Field(min_length=2, max_length=2)
    carrier_code: str = Field(min_length=1, max_length=32)
    service_level: str = "standard"
    priority: int = Field(default=100, ge=0, le=1_000_000)
    cod_supported: bool = False
    active: bool = True
    config: dict = Field(default_factory=dict)


# ---------------- E · one-click agent/frontend setup ----------------
setup_router = APIRouter(prefix="/v1/erp/apac/setup",
                         tags=["shop-erp-apac-setup"])


class CustomerProfileSetupIn(BaseModel):
    contact_id: str = Field(min_length=1, max_length=36)
    user_id: str = ""
    tier: str = "bronze"


class ApacSetupIn(BaseModel):
    mode: Literal["preview", "apply"] = "preview"
    request_id: str = Field(min_length=1, max_length=128)
    providers: list[ProviderIn] = Field(default_factory=list)
    preferences: list[PreferenceIn] = Field(default_factory=list)
    customer_profiles: list[CustomerProfileSetupIn] = Field(
        default_factory=list)
    price_tiers: list[TierIn] = Field(default_factory=list)
    payment_methods: list[PaymentMethodIn] = Field(default_factory=list)
    tax_rules: list[TaxRuleIn] = Field(default_factory=list)
    carrier_routes: list[CarrierRouteIn] = Field(default_factory=list)


@setup_router.get("/schema")
async def setup_schema(auth: AuthContext = Depends(_erp_admin)):
    return apac.apac_setup_schema()


@setup_router.post("")
async def configure_setup(req: ApacSetupIn,
                          auth: AuthContext = Depends(_erp_admin),
                          support_db=Depends(get_db_support),
                          catalog_db=Depends(get_db_catalog),
                          order_db=Depends(get_db_order)):
    config = req.model_dump()
    try:
        result = await apac.configure_apac_setup(
            support_db=support_db, catalog_db=catalog_db, order_db=order_db,
            tenant_id=auth.tenant_id, config=config,
            dry_run=req.mode == "preview")
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    return {"request_id": req.request_id, **result}


@payments_router.put("/methods")
async def put_payment_method(req: PaymentMethodIn,
                             auth: AuthContext = Depends(_erp_admin),
                             db=Depends(get_db_order)):
    try:
        row = await apac.register_payment_method(
            db, tenant_id=auth.tenant_id, code=req.code,
            display_name=req.display_name, kind=req.kind,
            countries=req.countries, currencies=req.currencies, cod=req.cod,
            enabled=req.enabled, config=req.config)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await db.commit()
    return {"id": row.id, "code": row.code,
            "available": bool(getattr(row, "available", False)),
            "availability": getattr(row, "availability", "")}


@payments_router.get("/methods")
async def list_payment_methods(
        country: str = "", currency: str = "",
        cod: bool | None = Query(default=None),
        auth: AuthContext = Depends(_erp_admin),
        db=Depends(get_db_order)):
    try:
        rows = await apac.list_payment_methods(
            db, tenant_id=auth.tenant_id, country=country, currency=currency,
            cod=cod, usable_only=True)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"methods": [{"code": r.code, "kind": r.kind, "cod": r.cod,
                         "countries": r.countries, "currencies": r.currencies,
                         "available": bool(getattr(r, "available", False)),
                         "availability": getattr(r, "availability", "")}
                        for r in rows]}


@tax_router.put("/rules")
async def put_tax_rule(req: TaxRuleIn, auth: AuthContext = Depends(_erp_admin),
                       db=Depends(get_db_order)):
    try:
        row = await apac.upsert_apac_tax_rule(
            db, tenant_id=auth.tenant_id, country=req.country,
            regime=req.regime, rate_bps=req.rate_bps,
            de_minimis_cents=req.de_minimis_cents,
            registration_threshold_cents=req.registration_threshold_cents,
            reverse_charge=req.reverse_charge,
            invoice_required=req.invoice_required, active=req.active,
            notes=req.notes,
            effective_from=_dt(req.effective_from),
            effective_to=_dt(req.effective_to))
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await db.commit()
    return {"id": row.id, "rate_bps": row.rate_bps,
            "source": "operator_configured", "authoritative": False,
            "incoterm": "DDU", "collected": False}


@tax_router.get("/rate")
async def tax_rate(country: str,
                   amount_cents: int = Query(default=0, ge=0),
                   auth: AuthContext = Depends(_erp_admin),
                   db=Depends(get_db_order)):
    try:
        rate = await apac.effective_tax_rate(
            db, tenant_id=auth.tenant_id, country=country,
            amount_cents=amount_cents)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    # This endpoint reports the stored operator declaration only.  No tax
    # authority connector exists in E4, so it must not be presented as a
    # verified/pre-collected amount.  Checkout's DDU/DAP default remains
    # explicit and does not add this value to the payable total.
    return {"country": country.upper(), "rate_bps": rate,
            "source": "operator_configured", "authoritative": False,
            "incoterm": "DDU", "collected": False}


@carriers_router.put("/routes")
async def put_carrier_route(req: CarrierRouteIn,
                            auth: AuthContext = Depends(_erp_admin),
                            db=Depends(get_db_catalog)):
    try:
        row = await apac.upsert_carrier_route(
            db, tenant_id=auth.tenant_id, country=req.country,
            carrier_code=req.carrier_code, service_level=req.service_level,
            priority=req.priority, cod_supported=req.cod_supported,
            active=req.active, config=req.config)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    await db.commit()
    available, availability = apac._carrier_integration_status(
        row.carrier_code)
    return {"id": row.id, "carrier_code": row.carrier_code,
            "available": available, "availability": availability}


@carriers_router.get("/route")
async def route_carrier(country: str, cod: bool = False,
                        auth: AuthContext = Depends(_erp_admin),
                        db=Depends(get_db_catalog)):
    try:
        rows = await apac.route_carrier(
            db, tenant_id=auth.tenant_id, country=country, cod=cod,
            available_only=True)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"routes": [{"carrier_code": r.carrier_code,
                        "service_level": r.service_level,
                        "priority": r.priority,
                        "available": True,
                        "availability": "integrated"} for r in rows]}
