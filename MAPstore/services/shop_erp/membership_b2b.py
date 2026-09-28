"""Tenant-scoped membership and B2B quote services.

This module is deliberately separate from the older APAC facade.  E2/E3
mutations are financial/customer facts, so they need stricter invariants than
the original thin facade provides:

* ledger idempotency keys are scoped to a tenant *and* replayed payload;
* balance changes lock the profile before applying a delta;
* subscriptions create only unpaid invoice Orders through the Order
  authority; a missing authority never advances a billing schedule;
* quote state transitions always scope the quote to the caller's tenant; and
* quote-to-order handoff delegates to Order's explicit idempotent authority
  route and records the returned order id only after that authority succeeds.

The models remain ERP-owned (see ``db_bindings.TABLE_DB``).  CRM contacts are
read only as the identity authority for weak ``contact_id`` references; no
Order ORM models are imported here.
"""
from __future__ import annotations

import hashlib
import json
import calendar
import re
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from fastapi import HTTPException
from sqlalchemy import case, select
from sqlalchemy.exc import IntegrityError

from MAPstore.backend.domain.e2_customers import (
    CUSTOMER_TIERS,
    CustomerPointsLedger,
    CustomerProfile,
    CustomerStoreCredit,
    CustomerSubscription,
    SubscriptionBillingReceipt,
    TIER_BRONZE,
)
from MAPstore.backend.domain.e3_b2b import (
    B2bPriceTier,
    B2bQuoteLine,
    B2bQuoteRequest,
)
from MAPstore.backend.domain.erp_models import CrmContact


class BillingAuthorityUnavailable(RuntimeError):
    """Raised when a schedule cannot be turned into an authoritative charge."""


class QuoteStateError(ValueError):
    """A quote is missing or cannot make the requested state transition."""


class QuoteOrderHandoffUnavailable(RuntimeError):
    """Order does not expose the required quote handoff authority."""


SUBSCRIPTION_STATUSES = frozenset({"active", "paused", "cancelled", "expired"})
SUBSCRIPTION_INTERVALS = frozenset({"day", "week", "month", "quarter", "year"})
SUBSCRIPTION_TRANSITIONS: dict[str, frozenset[str]] = {
    "active": frozenset({"pause", "cancel", "expire"}),
    "paused": frozenset({"resume", "cancel", "expire"}),
    "cancelled": frozenset(),
    "expired": frozenset(),
}

QUOTE_STATUSES = frozenset({
    "draft", "submitted", "approved", "rejected", "cancelled", "expired",
})
QUOTE_TRANSITIONS: dict[str, frozenset[str]] = {
    "draft": frozenset({"submit", "cancel", "expire"}),
    "submitted": frozenset({"approve", "reject", "cancel", "expire"}),
    "approved": frozenset({"cancel"}),
    "rejected": frozenset(),
    "cancelled": frozenset(),
    "expired": frozenset(),
}

_ALLOWED_CREDIT_TERMS = frozenset({0, 15, 30, 45, 60, 90})
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_MAX_LEDGER_DELTA = 100_000_000


async def require_active_contact(db, *, tenant_id: str, contact_id: str,
                                 lock: bool = True) -> CrmContact:
    """Resolve the CRM identity that owns a membership/B2B write.

    E2/E3 rows intentionally keep a weak ``contact_id`` reference.  Every
    write therefore re-checks the CRM authority in the same transaction and
    takes its row lock before creating a profile, ledger entry, subscription,
    or quote.  This serializes writers with CRM merge and prevents a request
    racing a merge from recreating a profile for the retired identity.
    """
    tenant_id = _tenant(tenant_id)
    contact_id = _required(contact_id, "contact_id")
    query = select(CrmContact).where(
        CrmContact.tenant_id == tenant_id,
        CrmContact.id == contact_id,
        CrmContact.archived_at.is_(None),
        CrmContact.merged_into_id.is_(None),
    )
    if lock:
        query = query.with_for_update()
    contact = await db.scalar(query)
    if contact is None:
        historical = await db.scalar(select(CrmContact.id).where(
            CrmContact.tenant_id == tenant_id,
            CrmContact.id == contact_id,
        ))
        if historical is not None:
            raise ValueError("contact is archived or has been merged")
        raise ValueError("contact not found")
    return contact


def _now() -> datetime:
    return datetime.utcnow()


def _uid() -> str:
    return str(uuid.uuid4())


def _quote_no() -> str:
    return f"Q-{uuid.uuid4().hex[:12].upper()}"


def _tenant(value: str) -> str:
    tenant_id = str(value or "").strip()
    if not tenant_id or len(tenant_id) > 36:
        raise ValueError("tenant_id is required")
    return tenant_id


def _required(value: str, name: str, max_length: int = 36) -> str:
    result = str(value or "").strip()
    if not result or len(result) > max_length:
        raise ValueError(f"{name} is required")
    return result


def _currency(value: str) -> str:
    currency = str(value or "").strip().upper()
    if not _CURRENCY.fullmatch(currency):
        raise ValueError("currency must be a three-letter ISO code")
    return currency


def _integer(value: Any, name: str) -> int:
    if isinstance(value, bool):
        raise ValueError(f"{name} must be an integer")
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{name} must be an integer") from exc
    return result


def _naive_dt(value: datetime | str | None) -> datetime | None:
    if value is None or value == "":
        return None
    if not isinstance(value, datetime):
        value = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if value.tzinfo is not None:
        value = value.astimezone(timezone.utc)
    return value.replace(tzinfo=None)


async def get_profile(db, *, tenant_id: str, contact_id: str) -> CustomerProfile | None:
    """Load one profile with the tenant predicate included in the query."""
    tenant_id = _tenant(tenant_id)
    contact_id = _required(contact_id, "contact_id")
    return await db.scalar(select(CustomerProfile).where(
        CustomerProfile.tenant_id == tenant_id,
        CustomerProfile.contact_id == contact_id,
    ))


async def get_or_create_profile(
        db, *, tenant_id: str, contact_id: str, user_id: str = "",
        tier: str = TIER_BRONZE) -> CustomerProfile:
    tenant_id = _tenant(tenant_id)
    contact_id = _required(contact_id, "contact_id")
    await require_active_contact(
        db, tenant_id=tenant_id, contact_id=contact_id)
    if tier not in CUSTOMER_TIERS:
        raise ValueError(f"unknown customer tier: {tier}")
    user_id = str(user_id or "").strip()
    row = await db.scalar(select(CustomerProfile).where(
        CustomerProfile.tenant_id == tenant_id,
        CustomerProfile.contact_id == contact_id,
    ))
    if row is None:
        try:
            # The unique tenant/contact key is the creation authority.  A
            # savepoint keeps the outer request transaction usable when two
            # workers create the same profile concurrently.
            async with db.begin_nested():
                row = CustomerProfile(
                    tenant_id=tenant_id, contact_id=contact_id,
                    user_id=user_id, tier=tier,
                )
                db.add(row)
                await db.flush()
        except IntegrityError:
            row = await db.scalar(select(CustomerProfile).where(
                CustomerProfile.tenant_id == tenant_id,
                CustomerProfile.contact_id == contact_id,
            ))
            if row is None:
                raise
    else:
        # A ledger call's default bronze must never downgrade an existing tier.
        if user_id and not row.user_id:
            row.user_id = user_id
        if tier != TIER_BRONZE and row.tier != tier:
            row.tier = tier
        await db.flush()
    return row


async def _locked_profile(db, *, tenant_id: str,
                          contact_id: str) -> CustomerProfile:
    """Lock an existing profile for an atomic balance mutation.

    PostgreSQL honors ``FOR UPDATE``.  SQLite ignores it, which is sufficient
    for the local test database; production uses PostgreSQL for this owner.
    """
    tenant_id = _tenant(tenant_id)
    contact_id = _required(contact_id, "contact_id")
    await require_active_contact(
        db, tenant_id=tenant_id, contact_id=contact_id)
    row = await db.scalar(select(CustomerProfile).where(
        CustomerProfile.tenant_id == tenant_id,
        CustomerProfile.contact_id == contact_id,
    ).with_for_update())
    if row is None:
        try:
            async with db.begin_nested():
                row = CustomerProfile(
                    tenant_id=tenant_id, contact_id=contact_id,
                    tier=TIER_BRONZE,
                )
                db.add(row)
                await db.flush()
        except IntegrityError:
            row = await db.scalar(select(CustomerProfile).where(
                CustomerProfile.tenant_id == tenant_id,
                CustomerProfile.contact_id == contact_id,
            ))
        row = await db.scalar(select(CustomerProfile).where(
            CustomerProfile.tenant_id == tenant_id,
            CustomerProfile.contact_id == contact_id,
        ).with_for_update())
        if row is None:
            raise ValueError("customer profile could not be created")
    return row


async def _replayed_points(db, *, tenant_id: str, contact_id: str,
                           delta: int, reason: str, ref_id: str,
                           idempotency_key: str) -> CustomerProfile | None:
    existing = await db.scalar(select(CustomerPointsLedger).where(
        CustomerPointsLedger.tenant_id == tenant_id,
        CustomerPointsLedger.idempotency_key == idempotency_key,
    ))
    if existing is None:
        return None
    profile = await db.get(CustomerProfile, existing.profile_id)
    if profile is None or profile.tenant_id != tenant_id:
        raise ValueError("points ledger references an invalid profile")
    if (profile.contact_id != contact_id or existing.delta != delta
            or existing.reason != reason or existing.ref_id != ref_id):
        raise ValueError("idempotency_key was already used for another points adjustment")
    return profile


async def adjust_points(db, *, tenant_id: str, contact_id: str, delta: int,
                        reason: str = "", ref_id: str = "",
                        idempotency_key: str = "") -> CustomerProfile:
    tenant_id = _tenant(tenant_id)
    contact_id = _required(contact_id, "contact_id")
    await require_active_contact(
        db, tenant_id=tenant_id, contact_id=contact_id)
    key = _required(idempotency_key, "idempotency_key", 128)
    delta = _integer(delta, "delta")
    if abs(delta) > _MAX_LEDGER_DELTA:
        raise ValueError("delta is outside the allowed range")
    reason = str(reason or "")
    ref_id = str(ref_id or "")
    if len(reason) > 64 or len(ref_id) > 64:
        raise ValueError("reason/ref_id is too long")
    replay = await _replayed_points(
        db, tenant_id=tenant_id, contact_id=contact_id, delta=delta,
        reason=reason, ref_id=ref_id, idempotency_key=key)
    if replay is not None:
        return replay
    # Do not create a zero-balance profile for a debit that is guaranteed to
    # fail.  Besides being cleaner, this keeps a rejected request mutation
    # free for callers that reuse their transaction after catching ValueError.
    if delta < 0 and await get_profile(
            db, tenant_id=tenant_id, contact_id=contact_id) is None:
        raise ValueError("insufficient points balance")
    profile = await _locked_profile(
        db, tenant_id=tenant_id, contact_id=contact_id)
    # Another request with the same key may have committed while this request
    # waited for the profile row lock.  Recheck after the lock, not only
    # before it, to make same-profile retries race-safe.
    replay = await _replayed_points(
        db, tenant_id=tenant_id, contact_id=contact_id, delta=delta,
        reason=reason, ref_id=ref_id, idempotency_key=key)
    if replay is not None:
        return replay
    balance = int(profile.points_balance or 0)
    if balance + delta < 0:
        raise ValueError("insufficient points balance")
    balance += delta
    try:
        async with db.begin_nested():
            profile.points_balance = balance
            db.add(CustomerPointsLedger(
                tenant_id=tenant_id, profile_id=profile.id, delta=delta,
                balance_after=balance, reason=reason, ref_id=ref_id,
                idempotency_key=key,
            ))
            await db.flush()
    except IntegrityError:
        await db.refresh(profile)
        replay = await _replayed_points(
            db, tenant_id=tenant_id, contact_id=contact_id, delta=delta,
            reason=reason, ref_id=ref_id, idempotency_key=key)
        if replay is None:
            raise
        return replay
    return profile


async def _replayed_credit(db, *, tenant_id: str, contact_id: str,
                           amount_cents: int, reason: str, ref_id: str,
                           idempotency_key: str) -> CustomerProfile | None:
    existing = await db.scalar(select(CustomerStoreCredit).where(
        CustomerStoreCredit.tenant_id == tenant_id,
        CustomerStoreCredit.idempotency_key == idempotency_key,
    ))
    if existing is None:
        return None
    profile = await db.get(CustomerProfile, existing.profile_id)
    if profile is None or profile.tenant_id != tenant_id:
        raise ValueError("store-credit ledger references an invalid profile")
    if (profile.contact_id != contact_id
            or existing.amount_cents != amount_cents
            or existing.reason != reason or existing.ref_id != ref_id):
        raise ValueError("idempotency_key was already used for another store-credit adjustment")
    return profile


async def adjust_store_credit(db, *, tenant_id: str, contact_id: str,
                              amount_cents: int, reason: str = "",
                              ref_id: str = "",
                              idempotency_key: str = "") -> CustomerProfile:
    tenant_id = _tenant(tenant_id)
    contact_id = _required(contact_id, "contact_id")
    await require_active_contact(
        db, tenant_id=tenant_id, contact_id=contact_id)
    key = _required(idempotency_key, "idempotency_key", 128)
    amount_cents = _integer(amount_cents, "amount_cents")
    if abs(amount_cents) > _MAX_LEDGER_DELTA:
        raise ValueError("amount_cents is outside the allowed range")
    reason = str(reason or "")
    ref_id = str(ref_id or "")
    if len(reason) > 64 or len(ref_id) > 64:
        raise ValueError("reason/ref_id is too long")
    replay = await _replayed_credit(
        db, tenant_id=tenant_id, contact_id=contact_id,
        amount_cents=amount_cents, reason=reason, ref_id=ref_id,
        idempotency_key=key)
    if replay is not None:
        return replay
    if amount_cents < 0 and await get_profile(
            db, tenant_id=tenant_id, contact_id=contact_id) is None:
        raise ValueError("insufficient store credit")
    profile = await _locked_profile(
        db, tenant_id=tenant_id, contact_id=contact_id)
    replay = await _replayed_credit(
        db, tenant_id=tenant_id, contact_id=contact_id,
        amount_cents=amount_cents, reason=reason, ref_id=ref_id,
        idempotency_key=key)
    if replay is not None:
        return replay
    balance = int(profile.store_credit_cents or 0)
    if balance + amount_cents < 0:
        raise ValueError("insufficient store credit")
    balance += amount_cents
    try:
        async with db.begin_nested():
            profile.store_credit_cents = balance
            db.add(CustomerStoreCredit(
                tenant_id=tenant_id, profile_id=profile.id,
                amount_cents=amount_cents, balance_after_cents=balance,
                reason=reason, ref_id=ref_id, idempotency_key=key,
            ))
            await db.flush()
    except IntegrityError:
        await db.refresh(profile)
        replay = await _replayed_credit(
            db, tenant_id=tenant_id, contact_id=contact_id,
            amount_cents=amount_cents, reason=reason, ref_id=ref_id,
            idempotency_key=key)
        if replay is None:
            raise
        return replay
    return profile


async def _refresh_subscribed(db, profile: CustomerProfile) -> None:
    active_id = await db.scalar(select(CustomerSubscription.id).where(
        CustomerSubscription.tenant_id == profile.tenant_id,
        CustomerSubscription.profile_id == profile.id,
        CustomerSubscription.status == "active",
    ).limit(1))
    profile.subscribed = active_id is not None


async def create_subscription(
        db, *, tenant_id: str, contact_id: str, product_id: str,
        variant_id: str = "", quantity: int = 1, interval: str = "month",
        next_billing_at: datetime | str | None = None,
        now: datetime | None = None) -> CustomerSubscription:
    tenant_id = _tenant(tenant_id)
    contact_id = _required(contact_id, "contact_id")
    product_id = _required(product_id, "product_id")
    quantity = _integer(quantity, "quantity")
    if quantity < 1:
        raise ValueError("quantity must be positive")
    interval = str(interval or "").strip().lower()
    if interval not in SUBSCRIPTION_INTERVALS:
        raise ValueError(f"unsupported subscription interval: {interval}")
    variant_id = str(variant_id or "").strip()
    if len(variant_id) > 36:
        raise ValueError("variant_id is too long")
    schedule = _naive_dt(next_billing_at)
    # No implicit charge is made here.  A caller that has obtained billing
    # authority must explicitly provide the next schedule; omitted schedules
    # remain unscheduled instead of pretending that an initial order was paid.
    profile = await _locked_profile(
        db, tenant_id=tenant_id, contact_id=contact_id)
    row = CustomerSubscription(
        tenant_id=tenant_id, profile_id=profile.id, product_id=product_id,
        variant_id=variant_id, quantity=quantity, interval=interval,
        status="active", next_billing_at=schedule,
    )
    db.add(row)
    await db.flush()
    await _refresh_subscribed(db, profile)
    return row


async def list_due_subscriptions(db, *, tenant_id: str,
                                 at: datetime | None = None,
                                 limit: int = 200) -> list[CustomerSubscription]:
    """Read due schedules without billing or changing any subscription state."""
    tenant_id = _tenant(tenant_id)
    at = _naive_dt(at) or _now()
    limit = min(max(_integer(limit, "limit"), 1), 500)
    return list((await db.scalars(select(CustomerSubscription).where(
        CustomerSubscription.tenant_id == tenant_id,
        CustomerSubscription.status == "active",
        CustomerSubscription.next_billing_at.is_not(None),
        CustomerSubscription.next_billing_at <= at,
    ).order_by(CustomerSubscription.next_billing_at,
               CustomerSubscription.id).limit(limit))).all())


def _subscription_period_key(value: datetime) -> str:
    """Canonical UTC-naive schedule key for one subscription billing period."""
    return _naive_dt(value).isoformat(timespec="seconds")


def _subscription_order_key(tenant_id: str, subscription_id: str,
                            period_key: str) -> str:
    """Order's global checkout key, namespaced by tenant and billing period."""
    raw = f"subscription-invoice:{tenant_id}:{subscription_id}:{period_key}"
    return "subscription-invoice:" + hashlib.sha256(
        raw.encode("utf-8")).hexdigest()


def _advance_subscription_schedule(value: datetime, interval: str) -> datetime:
    """Advance a schedule without overflowing short calendar months."""
    value = _naive_dt(value)
    if interval == "day":
        return value + timedelta(days=1)
    if interval == "week":
        return value + timedelta(days=7)
    months = 3 if interval == "quarter" else 12 if interval == "year" else 1
    month_index = value.month - 1 + months
    year, month_index = value.year + month_index // 12, month_index % 12
    month = month_index + 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


def _snapshot_dict(value: Any) -> dict:
    if isinstance(value, dict):
        return dict(value)
    return dict(vars(value)) if value is not None else {}


async def _subscription_catalog_snapshot(
        *, tenant_id: str, product_id: str, variant_id: str,
        catalog_authority: Any = None) -> tuple[dict, dict]:
    """Resolve the current tenant-owned Catalog item for a billing attempt."""
    if catalog_authority is None:
        from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
        catalog_authority = catalog_client
    try:
        product = _snapshot_dict(await catalog_authority.product(
            tenant_id=tenant_id, product_id=product_id))
    except HTTPException:
        raise
    except Exception as exc:
        raise BillingAuthorityUnavailable(
            "catalog authority is unavailable; billing was not created") from exc
    if not product or not isinstance(product.get("id"), str) \
            or product.get("id") != product_id:
        raise ValueError("subscription catalog product not found")
    if (not isinstance(product.get("tenant_id"), str)
            or product.get("tenant_id") != tenant_id):
        raise ValueError("subscription catalog product tenant mismatch")
    # Catalog is authoritative.  A missing field is not an affirmative
    # authority response: do not let an incomplete RPC snapshot bill.
    if product.get("active") is not True:
        raise ValueError("subscription catalog product is inactive")
    if not isinstance(product.get("name"), str) or not product["name"].strip():
        raise ValueError("subscription catalog product name is invalid")
    try:
        currency = _currency(product.get("currency"))
    except (TypeError, ValueError) as exc:
        raise ValueError("subscription catalog currency is invalid") from exc
    if (isinstance(product.get("price_cents"), bool)
            or not isinstance(product.get("price_cents"), int)
            or product["price_cents"] < 0):
        raise ValueError("subscription catalog price is invalid")

    variant: dict = {}
    if variant_id:
        try:
            variants = await catalog_authority.variants(
                tenant_id=tenant_id, product_ids=[product_id],
                include_inactive=False)
        except HTTPException:
            raise
        except Exception as exc:
            raise BillingAuthorityUnavailable(
                "catalog authority is unavailable; billing was not created") from exc
        if not isinstance(variants, list):
            raise ValueError("subscription catalog variants are invalid")
        for candidate in variants:
            candidate = _snapshot_dict(candidate)
            if (candidate.get("id") == variant_id
                    and candidate.get("product_id") == product_id
                    and candidate.get("tenant_id") == tenant_id
                    and candidate.get("active") is True):
                variant = candidate
                break
        if not variant:
            raise ValueError("subscription catalog variant not found")
        if not isinstance(variant.get("id"), str) \
                or not isinstance(variant.get("product_id"), str) \
                or not isinstance(variant.get("tenant_id"), str):
            raise ValueError("subscription catalog variant identity is invalid")
        if not isinstance(variant.get("sku"), str) or not variant["sku"].strip():
            raise ValueError("subscription catalog variant SKU is invalid")
        if (isinstance(variant.get("price_cents"), bool)
                or not isinstance(variant.get("price_cents"), int)
                or variant["price_cents"] < 0):
            raise ValueError("subscription catalog variant price is invalid")

    try:
        product_price = _integer(product["price_cents"], "catalog price_cents")
        variant_price = _integer(variant["price_cents"],
                                 "catalog variant price_cents") if variant else 0
    except ValueError as exc:
        raise ValueError("subscription catalog price is invalid") from exc
    unit_price = variant_price or product_price
    if unit_price < 0:
        raise ValueError("subscription catalog price is invalid")
    product_snapshot = {
        "id": product_id, "tenant_id": tenant_id,
        "name": product["name"].strip(),
        "currency": currency, "price_cents": product_price,
        "active": True,
    }
    variant_snapshot = ({
        "id": variant_id, "product_id": product_id,
        "tenant_id": tenant_id, "sku": str(variant.get("sku") or ""),
        "label": str(variant.get("label") or ""),
        "price_cents": variant_price, "active": True,
    } if variant else {})
    return product_snapshot, variant_snapshot | {
        "unit_price_cents": unit_price,
    }


def _subscription_payload_hash(payload: dict) -> str:
    return hashlib.sha256(json.dumps(
        payload, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False).encode("utf-8")).hexdigest()


async def _mark_subscription_billing_failed(db, receipt_id: str,
                                             error: str) -> None:
    row = await db.scalar(select(SubscriptionBillingReceipt).where(
        SubscriptionBillingReceipt.id == receipt_id).with_for_update())
    if row is not None:
        row.status = "failed"
        row.last_error = str(error or "")[:2000]
        await db.commit()


async def bill_subscription(
        db, *, tenant_id: str, subscription_id: str,
        idempotency_key: str = "", now: datetime | None = None,
        order_authority: Any = None, catalog_authority: Any = None) -> dict:
    """Create one current-period unpaid invoice Order for a subscription.

    A receipt is committed before crossing into Order.  Order owns the stock
    reservation and its own idempotency/compensation coordinator; this ERP
    receipt only advances the subscription after Order returns a confirmed
    ``pending_payment`` invoice Order.
    """
    tenant_id = _tenant(tenant_id)
    subscription_id = _required(subscription_id, "subscription_id")
    key = _required(idempotency_key, "idempotency_key", 128)
    at = _naive_dt(now) or _now()

    subscription = await db.scalar(select(CustomerSubscription).where(
        CustomerSubscription.id == subscription_id,
        CustomerSubscription.tenant_id == tenant_id).with_for_update())
    if subscription is None:
        raise ValueError("subscription not found")

    # Lookup by caller key first so replay still works after a successful call
    # advanced next_billing_at to the following period.
    receipt = await db.scalar(select(SubscriptionBillingReceipt).where(
        SubscriptionBillingReceipt.tenant_id == tenant_id,
        SubscriptionBillingReceipt.idempotency_key == key).with_for_update())
    if receipt is not None:
        if receipt.subscription_id != subscription_id:
            raise ValueError("idempotency key was already used for another subscription")
        if receipt.status == "completed" and receipt.order_id:
            return {"subscription_id": subscription_id,
                    "billing_period_key": receipt.billing_period_key,
                    "order_id": receipt.order_id, "status": "pending_payment",
                    "payment_provider": "invoice", "deduplicated": True,
                    "billing_receipt_id": receipt.id,
                    "next_billing_at": (subscription.next_billing_at.isoformat()
                                         if subscription.next_billing_at else None)}
        payload = dict(receipt.payload or {})
        period_key = receipt.billing_period_key
        if not payload or not receipt.request_hash:
            raise BillingAuthorityUnavailable(
                "subscription billing receipt is incomplete")
        # A failed attempt is retried with the same frozen Catalog price
        # snapshot.  It is never re-priced under a caller's retry.
        request_hash = receipt.request_hash
        if receipt.status not in {"failed", "started", "creating"}:
            raise BillingAuthorityUnavailable(
                "subscription billing receipt requires reconciliation")
    else:
        if subscription.status != "active":
            raise ValueError(f"cannot bill subscription in {subscription.status}")
        if subscription.next_billing_at is None or subscription.next_billing_at > at:
            raise ValueError("subscription is not due")
        period_key = _subscription_period_key(subscription.next_billing_at)
        prior_period = await db.scalar(select(SubscriptionBillingReceipt).where(
            SubscriptionBillingReceipt.tenant_id == tenant_id,
            SubscriptionBillingReceipt.subscription_id == subscription_id,
            SubscriptionBillingReceipt.billing_period_key == period_key
        ).with_for_update())
        if prior_period is not None:
            raise ValueError("billing period is already claimed by another key")
        profile = await db.scalar(select(CustomerProfile).where(
            CustomerProfile.id == subscription.profile_id,
            CustomerProfile.tenant_id == tenant_id,
            CustomerProfile.contact_id.is_not(None)))
        if profile is None:
            raise ValueError("subscription profile not found")
        if not 1 <= int(subscription.quantity or 0) <= 100_000:
            raise ValueError("subscription quantity is outside the allowed range")
        product_snapshot, variant_data = await _subscription_catalog_snapshot(
            tenant_id=tenant_id, product_id=subscription.product_id,
            variant_id=subscription.variant_id or "",
            catalog_authority=catalog_authority)
        unit_price = int(variant_data["unit_price_cents"])
        line_total = int(subscription.quantity) * unit_price
        order_key = _subscription_order_key(tenant_id, subscription_id, period_key)
        payload = {
            "tenant_id": tenant_id, "subscription_id": subscription_id,
            "billing_period_key": period_key, "contact_id": profile.contact_id,
            "subscription_snapshot": {
                "subscription_id": subscription_id, "tenant_id": tenant_id,
                "billing_period_key": period_key,
                "profile_id": profile.id, "contact_id": profile.contact_id,
                "product_id": subscription.product_id,
                "variant_id": subscription.variant_id or "",
                "quantity": int(subscription.quantity),
                "interval": subscription.interval, "status": subscription.status,
                "billing_at": subscription.next_billing_at.isoformat(),
            },
            "contact_snapshot": {
                "profile_id": profile.id, "tenant_id": tenant_id,
                "contact_id": profile.contact_id, "user_id": profile.user_id or "",
            },
            "product_snapshot": product_snapshot,
            # A simple product has no variant snapshot.  Keep the derived
            # unit price in the line only; a truthy partial variant dict would
            # be (correctly) rejected by the Order authority.
            "variant_snapshot": (variant_data
                                  if subscription.variant_id else {}),
            "lines": [{
                "product_id": subscription.product_id,
                "variant_id": subscription.variant_id or "",
                "product_name": product_snapshot["name"],
                "variant_sku": variant_data.get("sku", ""),
                "variant_label": variant_data.get("label", ""),
                "qty": int(subscription.quantity),
                "unit_price_cents": unit_price,
                "line_total_cents": line_total,
            }],
            "currency": product_snapshot["currency"],
            "subtotal_cents": line_total, "discount_cents": 0,
            "tax_cents": 0, "total_cents": line_total,
            "idempotency_key": order_key,
            "caller_idempotency_key": key,
        }
        request_hash = _subscription_payload_hash(payload)
        receipt = SubscriptionBillingReceipt(
            tenant_id=tenant_id, subscription_id=subscription_id,
            billing_period_key=period_key, idempotency_key=key,
            request_hash=request_hash, status="started", payload=payload,
            attempt=1)
        db.add(receipt)
        try:
            await db.flush()
            await db.commit()
        except IntegrityError:
            await db.rollback()
            receipt = await db.scalar(select(SubscriptionBillingReceipt).where(
                SubscriptionBillingReceipt.tenant_id == tenant_id,
                SubscriptionBillingReceipt.idempotency_key == key).with_for_update())
            if receipt is None or receipt.subscription_id != subscription_id:
                raise ValueError("billing period is already claimed")
            if receipt.request_hash != request_hash:
                raise ValueError("idempotency key was already used for another billing payload")
            payload = dict(receipt.payload or {})
            period_key = receipt.billing_period_key

    # Failed receipt retries advance only this durable attempt counter; the
    # derived Order key remains period-scoped so one period cannot duplicate.
    if receipt.status == "failed":
        receipt.attempt = int(receipt.attempt or 1) + 1
    receipt.status = "creating"
    receipt.last_error = ""
    await db.commit()

    if order_authority is None:
        from MAPstore.services.shop_erp.order_client import erp_order_client
        order_authority = erp_order_client
    create = getattr(order_authority, "create_order_from_subscription_invoice", None)
    if not callable(create) and callable(order_authority):
        create = order_authority
    if not callable(create):
        await _mark_subscription_billing_failed(
            db, receipt.id, "Order service has no subscription invoice route")
        raise BillingAuthorityUnavailable(
            "Order service has no subscription invoice route")
    try:
        result = await create(payload)
    except Exception as exc:
        await _mark_subscription_billing_failed(db, receipt.id, str(exc))
        if isinstance(exc, HTTPException):
            raise
        raise BillingAuthorityUnavailable(
            "Order authority is unavailable; billing was not confirmed") from exc
    if not isinstance(result, dict):
        await _mark_subscription_billing_failed(
            db, receipt.id, "Order invoice response was invalid")
        raise BillingAuthorityUnavailable("Order invoice response was invalid")
    order_id = str(result.get("order_id") or "").strip()
    result_status = str(result.get("status") or "")
    payment_provider = str(result.get("payment_provider") or "")
    if not order_id or result_status != "pending_payment" or payment_provider != "invoice":
        await _mark_subscription_billing_failed(
            db, receipt.id, "Order did not confirm an unpaid invoice")
        raise BillingAuthorityUnavailable(
            "Order did not confirm an unpaid invoice")

    # Order has acknowledged its durable write.  Advance only this due period;
    # if a concurrent pause/cancel changed the schedule, retain that decision.
    locked = await db.scalar(select(CustomerSubscription).where(
        CustomerSubscription.id == subscription_id,
        CustomerSubscription.tenant_id == tenant_id).with_for_update())
    if locked is None:
        raise BillingAuthorityUnavailable("subscription disappeared during billing")
    receipt.order_id = order_id
    receipt.status = "completed"
    receipt.payload = {**payload, "order_id": order_id,
                       "order_status": result_status,
                       "payment_provider": payment_provider}
    receipt.last_error = ""
    if (locked.status == "active" and locked.next_billing_at is not None
            and _subscription_period_key(locked.next_billing_at) == period_key):
        locked.last_billed_at = at
        locked.next_billing_at = _advance_subscription_schedule(
            locked.next_billing_at, locked.interval)
    else:
        locked.last_billed_at = at
    await db.commit()
    return {"subscription_id": subscription_id,
            "billing_period_key": period_key, "order_id": order_id,
            "status": result_status, "payment_provider": payment_provider,
            "deduplicated": bool(result.get("deduplicated", False)),
            "billing_receipt_id": receipt.id,
            "next_billing_at": (locked.next_billing_at.isoformat()
                                 if locked.next_billing_at else None)}


async def transition_subscription(
        db, *, subscription_id: str, action: str, tenant_id: str,
        now: datetime | None = None) -> CustomerSubscription:
    tenant_id = _tenant(tenant_id)
    subscription_id = _required(subscription_id, "subscription_id")
    action = str(action or "").strip().lower()
    row = await db.scalar(select(CustomerSubscription).where(
        CustomerSubscription.id == subscription_id,
        CustomerSubscription.tenant_id == tenant_id,
    ).with_for_update())
    if row is None:
        raise ValueError("subscription not found")
    if action == "bill":
        # Loading first preserves the tenant-scoped not-found behavior.  This
        # is an intentional hard stop: timestamps are not a billing receipt.
        raise BillingAuthorityUnavailable(
            "billing authority is unavailable; no order was created")
    if action not in SUBSCRIPTION_TRANSITIONS.get(row.status, frozenset()):
        raise ValueError(f"invalid subscription transition {row.status} -> {action}")
    now = _naive_dt(now) or _now()
    profile = await db.get(CustomerProfile, row.profile_id)
    if profile is None or profile.tenant_id != tenant_id:
        raise ValueError("subscription profile not found")
    if action == "pause":
        row.status = "paused"
    elif action == "resume":
        row.status = "active"
    elif action == "cancel":
        row.status = "cancelled"
        row.cancelled_at = now
    elif action == "expire":
        row.status = "expired"
    await db.flush()
    await _refresh_subscribed(db, profile)
    return row


async def upsert_price_tier(
        db, *, tenant_id: str, product_id: str = "", variant_id: str = "",
        name: str = "", min_qty: int = 1, unit_price_cents: int = 0,
        currency: str = "USD", active: bool = True) -> B2bPriceTier:
    tenant_id = _tenant(tenant_id)
    product_id = str(product_id or "").strip()
    if len(product_id) > 36:
        raise ValueError("product_id is too long")
    variant_id = str(variant_id or "").strip()
    if len(variant_id) > 36:
        raise ValueError("variant_id is too long")
    min_qty = _integer(min_qty, "min_qty")
    unit_price_cents = _integer(unit_price_cents, "unit_price_cents")
    if min_qty < 1:
        raise ValueError("min_qty must be positive")
    if unit_price_cents < 0:
        raise ValueError("unit_price_cents must be non-negative")
    currency = _currency(currency)
    name = str(name or "")
    if len(name) > 64:
        raise ValueError("name is too long")
    row = await db.scalar(select(B2bPriceTier).where(
        B2bPriceTier.tenant_id == tenant_id,
        B2bPriceTier.product_id == product_id,
        B2bPriceTier.min_qty == min_qty,
    ))
    if row is not None and row.variant_id != variant_id:
        # The existing schema's unique key does not include variant_id.  Do
        # not overwrite another SKU's tier and silently misprice a quote.
        raise ValueError("a price tier already exists for this product and quantity")
    if row is None:
        row = B2bPriceTier(
            tenant_id=tenant_id, product_id=product_id, min_qty=min_qty)
        db.add(row)
    row.variant_id = variant_id
    row.name = name
    row.unit_price_cents = unit_price_cents
    row.currency = currency
    row.active = bool(active)
    await db.flush()
    return row


async def resolve_price_tier(db, *, tenant_id: str, product_id: str,
                             qty: int, variant_id: str = "",
                             currency: str = "",
                             default_price_cents: int = 0):
    tenant_id = _tenant(tenant_id)
    product_id = _required(product_id, "product_id")
    qty = _integer(qty, "qty")
    if qty < 1:
        raise ValueError("qty must be positive")
    variant_id = str(variant_id or "").strip()
    target_currency = _currency(currency) if currency else ""
    rows = list((await db.scalars(select(B2bPriceTier).where(
        B2bPriceTier.tenant_id == tenant_id,
        B2bPriceTier.active.is_(True),
        B2bPriceTier.product_id.in_([product_id, ""]),
        B2bPriceTier.variant_id.in_([variant_id, ""]),
        B2bPriceTier.min_qty <= qty,
    ).order_by(
        case((B2bPriceTier.product_id == product_id, 1), else_=0).desc(),
        case((B2bPriceTier.variant_id == variant_id, 1), else_=0).desc(),
        B2bPriceTier.min_qty.desc(),
        B2bPriceTier.id.desc(),
    ))).all())
    for row in rows:
        if target_currency and row.currency.upper() != target_currency:
            continue
        return row, int(row.unit_price_cents)
    default_price_cents = _integer(default_price_cents, "default_price_cents")
    if default_price_cents > 0:
        return None, default_price_cents
    raise ValueError(f"no price tier for product {product_id} at qty {qty}")


def _line_values(item: dict) -> tuple[str, str, int, int]:
    if not isinstance(item, dict):
        raise ValueError("quote lines must be objects")
    product_id = _required(item.get("product_id", ""), "product_id")
    variant_id = str(item.get("variant_id", "") or "").strip()
    if len(variant_id) > 36:
        raise ValueError("variant_id is too long")
    qty = _integer(item.get("qty"), "qty")
    supplied_price = _integer(item.get("unit_price_cents", 0) or 0,
                              "unit_price_cents")
    if qty < 1:
        raise ValueError("qty must be positive")
    if supplied_price < 0:
        raise ValueError("unit_price_cents must be non-negative")
    return product_id, variant_id, qty, supplied_price


async def create_quote(
        db, *, tenant_id: str, contact_id: str, lines: list[dict],
        currency: str = "USD", credit_terms_days: int = 0, moq: int = 1,
        requested_by: str = "", notes: str = "",
        expires_at: datetime | str | None = None, discount_cents: int = 0,
        tax_cents: int = 0, now: datetime | None = None) -> B2bQuoteRequest:
    tenant_id = _tenant(tenant_id)
    contact_id = _required(contact_id, "contact_id")
    await require_active_contact(
        db, tenant_id=tenant_id, contact_id=contact_id)
    currency = _currency(currency)
    credit_terms_days = _integer(credit_terms_days, "credit_terms_days")
    moq = _integer(moq, "moq")
    if credit_terms_days not in _ALLOWED_CREDIT_TERMS:
        raise ValueError(f"invalid credit_terms_days: {credit_terms_days}")
    if moq < 1:
        raise ValueError("moq must be positive")
    if not lines:
        raise ValueError("quote must have at least one line")
    requested_by = str(requested_by or "")
    notes = str(notes or "")
    if len(requested_by) > 36 or len(notes) > 65_535:
        raise ValueError("quote metadata is too long")
    expires_at = _naive_dt(expires_at)
    now = _naive_dt(now) or _now()
    if expires_at is not None and expires_at <= now:
        raise ValueError("expires_at must be in the future")
    discount_cents = _integer(discount_cents, "discount_cents")
    tax_cents = _integer(tax_cents, "tax_cents")
    if discount_cents < 0 or tax_cents < 0:
        raise ValueError("discount_cents and tax_cents must be non-negative")

    computed: list[tuple[str, str, int, int, int]] = []
    seen: set[tuple[str, str]] = set()
    subtotal = 0
    for item in lines:
        product_id, variant_id, qty, supplied_price = _line_values(item)
        if qty < moq:
            raise ValueError(f"line qty {qty} is below MOQ {moq}")
        identity = (product_id, variant_id)
        if identity in seen:
            raise ValueError("duplicate product/variant lines are not allowed")
        seen.add(identity)
        _, unit_price = await resolve_price_tier(
            db, tenant_id=tenant_id, product_id=product_id,
            variant_id=variant_id, qty=qty, currency=currency,
            default_price_cents=supplied_price)
        line_total = qty * unit_price
        subtotal += line_total
        computed.append((product_id, variant_id, qty, unit_price, line_total))
    if discount_cents > subtotal:
        raise ValueError("discount_cents cannot exceed subtotal")
    total = subtotal - discount_cents + tax_cents
    if total < 0:
        raise ValueError("quote total cannot be negative")

    quote = B2bQuoteRequest(
        tenant_id=tenant_id, contact_id=contact_id, quote_no=_quote_no(),
        currency=currency, subtotal_cents=subtotal,
        discount_cents=discount_cents, tax_cents=tax_cents, total_cents=total,
        credit_terms_days=credit_terms_days, moq=moq, notes=notes,
        requested_by=requested_by, expires_at=expires_at,
    )
    db.add(quote)
    await db.flush()
    for product_id, variant_id, qty, unit_price, line_total in computed:
        db.add(B2bQuoteLine(
            tenant_id=tenant_id, quote_id=quote.id, product_id=product_id,
            variant_id=variant_id, qty=qty, unit_price_cents=unit_price,
            line_total_cents=line_total,
        ))
    await db.flush()
    return quote


async def get_quote(db, *, tenant_id: str,
                    quote_id: str) -> B2bQuoteRequest | None:
    tenant_id = _tenant(tenant_id)
    quote_id = _required(quote_id, "quote_id")
    return await db.scalar(select(B2bQuoteRequest).where(
        B2bQuoteRequest.id == quote_id,
        B2bQuoteRequest.tenant_id == tenant_id,
    ))


async def _transition_quote(db, *, tenant_id: str, quote_id: str,
                            action: str, actor_id: str = "",
                            now: datetime | None = None) -> B2bQuoteRequest:
    tenant_id = _tenant(tenant_id)
    quote_id = _required(quote_id, "quote_id")
    row = await db.scalar(select(B2bQuoteRequest).where(
        B2bQuoteRequest.id == quote_id,
        B2bQuoteRequest.tenant_id == tenant_id,
    ).with_for_update())
    if row is None:
        raise QuoteStateError("quote not found")
    action = str(action or "").strip().lower()
    if action != "expire":
        now_value = _naive_dt(now) or _now()
        if row.expires_at is not None and row.expires_at <= now_value:
            raise QuoteStateError("quote has expired")
    if action not in QUOTE_TRANSITIONS.get(row.status, frozenset()):
        raise QuoteStateError(f"cannot {action} quote in {row.status}")
    if action == "submit":
        row.status = "submitted"
    elif action == "approve":
        row.status = "approved"
        row.approved_by = str(actor_id or "")[:36]
        row.approved_at = _naive_dt(now) or _now()
    elif action == "reject":
        row.status = "rejected"
    elif action == "cancel":
        row.status = "cancelled"
    elif action == "expire":
        row.status = "expired"
    await db.flush()
    return row


async def submit_quote(db, *, tenant_id: str,
                       quote_id: str) -> B2bQuoteRequest:
    return await _transition_quote(
        db, tenant_id=tenant_id, quote_id=quote_id, action="submit")


async def approve_quote(db, *, tenant_id: str, quote_id: str,
                        approved_by: str = "",
                        now: datetime | None = None) -> B2bQuoteRequest:
    return await _transition_quote(
        db, tenant_id=tenant_id, quote_id=quote_id, action="approve",
        actor_id=approved_by, now=now)


async def reject_quote(db, *, tenant_id: str,
                       quote_id: str) -> B2bQuoteRequest:
    return await _transition_quote(
        db, tenant_id=tenant_id, quote_id=quote_id, action="reject")


async def cancel_quote(db, *, tenant_id: str,
                       quote_id: str) -> B2bQuoteRequest:
    return await _transition_quote(
        db, tenant_id=tenant_id, quote_id=quote_id, action="cancel")


async def expire_quotes(db, *, tenant_id: str,
                        now: datetime | None = None) -> int:
    tenant_id = _tenant(tenant_id)
    now = _naive_dt(now) or _now()
    rows = list((await db.scalars(select(B2bQuoteRequest).where(
        B2bQuoteRequest.tenant_id == tenant_id,
        B2bQuoteRequest.status.in_(("draft", "submitted")),
        B2bQuoteRequest.expires_at.is_not(None),
        B2bQuoteRequest.expires_at <= now,
    ).with_for_update())).all())
    for row in rows:
        row.status = "expired"
    await db.flush()
    return len(rows)


async def handoff_quote_to_order(
        db, *, tenant_id: str, quote_id: str,
        idempotency_key: str = "", order_authority: Any = None) -> dict:
    """Materialize one approved ERP quote through the Order authority.

    The ERP transaction only records the returned Order id after the Order
    service has committed.  The quote row lock serializes two keys for the
    same quote; Order's own idempotency receipt serializes the same key across
    quotes/processes.  This function never imports or writes Order ORM rows.
    """
    tenant_id = _tenant(tenant_id)
    quote_id = _required(quote_id, "quote_id")
    key = _required(idempotency_key, "idempotency_key", 128)
    quote = await db.scalar(select(B2bQuoteRequest).where(
        B2bQuoteRequest.id == quote_id,
        B2bQuoteRequest.tenant_id == tenant_id,
    ))
    if quote is None:
        raise QuoteStateError("quote not found")
    # Acquire the CRM identity lock before the quote lock.  CRM merge follows
    # this same contact -> quote order, so a handoff cannot snapshot the
    # retired contact or deadlock against a concurrent merge.
    await require_active_contact(
        db, tenant_id=tenant_id, contact_id=quote.contact_id)
    quote = await db.scalar(select(B2bQuoteRequest).where(
        B2bQuoteRequest.id == quote_id,
        B2bQuoteRequest.tenant_id == tenant_id,
    ).with_for_update())
    if quote is None:
        raise QuoteStateError("quote not found")
    if quote.status != "approved":
        raise QuoteStateError(f"cannot hand off quote in {quote.status}")
    now = _now()
    if quote.expires_at is not None and quote.expires_at <= now:
        raise QuoteStateError("quote has expired")

    # CustomerProfile is the membership/customer identity owned by this ERP
    # tenant.  Requiring the exact tenant+contact pair prevents a quote from
    # being turned into an order for a contact from another tenant (or for a
    # deleted/never-created contact).
    contact = await db.scalar(select(CustomerProfile).where(
        CustomerProfile.tenant_id == tenant_id,
        CustomerProfile.contact_id == quote.contact_id,
    ))
    if contact is None:
        raise QuoteStateError("quote contact not found")

    lines = list((await db.scalars(select(B2bQuoteLine).where(
        B2bQuoteLine.tenant_id == tenant_id,
        B2bQuoteLine.quote_id == quote.id).order_by(B2bQuoteLine.id))).all())
    if not lines:
        raise QuoteStateError("quote has no lines")

    line_snapshots: list[dict] = []
    subtotal = 0
    seen: set[tuple[str, str]] = set()
    for line in lines:
        product_id = _required(line.product_id, "product_id")
        variant_id = str(line.variant_id or "").strip()
        qty = _integer(line.qty, "qty")
        unit_price = _integer(line.unit_price_cents, "unit_price_cents")
        line_total = _integer(line.line_total_cents, "line_total_cents")
        if qty < 1 or qty > 100_000:
            raise QuoteStateError("quote line qty is outside the allowed range")
        if unit_price < 0 or line_total < 0 or line_total != qty * unit_price:
            raise QuoteStateError("quote line amount is invalid")
        identity = (product_id, variant_id)
        if identity in seen:
            raise QuoteStateError("quote contains duplicate product/variant lines")
        seen.add(identity)
        subtotal += line_total
        line_snapshots.append({
            "tenant_id": tenant_id,
            "quote_id": quote.id,
            "product_id": product_id,
            "variant_id": variant_id,
            "qty": qty,
            "unit_price_cents": unit_price,
            "line_total_cents": line_total,
        })

    currency = _currency(quote.currency)
    discount = _integer(quote.discount_cents, "discount_cents")
    tax = _integer(quote.tax_cents, "tax_cents")
    total = _integer(quote.total_cents, "total_cents")
    if discount < 0 or tax < 0 or discount > subtotal:
        raise QuoteStateError("quote discount/tax is invalid")
    if subtotal != _integer(quote.subtotal_cents, "subtotal_cents"):
        raise QuoteStateError("quote subtotal does not match its lines")
    if total != subtotal - discount + tax or total < 0:
        raise QuoteStateError("quote total does not match its lines")

    contact_snapshot = {
        "profile_id": contact.id,
        "tenant_id": contact.tenant_id,
        "contact_id": contact.contact_id,
        "user_id": contact.user_id or "",
        "tier": contact.tier or "",
    }
    quote_snapshot = {
        "quote_id": quote.id,
        "quote_no": quote.quote_no,
        "tenant_id": tenant_id,
        "contact_id": quote.contact_id,
        "status": quote.status,
        "currency": currency,
        "subtotal_cents": subtotal,
        "discount_cents": discount,
        "tax_cents": tax,
        "total_cents": total,
        "credit_terms_days": int(quote.credit_terms_days or 0),
        "moq": int(quote.moq or 0),
        "approved_at": quote.approved_at.isoformat() if quote.approved_at else None,
        "expires_at": quote.expires_at.isoformat() if quote.expires_at else None,
    }
    handoff_payload = {
        "tenant_id": tenant_id,
        "quote_id": quote.id,
        "contact_id": quote.contact_id,
        "quote_status": "approved",
        "quote_snapshot": quote_snapshot,
        "contact_snapshot": contact_snapshot,
        "lines": line_snapshots,
        "currency": currency,
        "subtotal_cents": subtotal,
        "discount_cents": discount,
        "tax_cents": tax,
        "total_cents": total,
        "credit_terms_days": int(quote.credit_terms_days or 0),
        "idempotency_key": key,
    }
    request_hash = hashlib.sha256(json.dumps(
        handoff_payload, sort_keys=True, separators=(",", ":"),
        ensure_ascii=False).encode("utf-8")).hexdigest()

    # A quote may only ever be replayed with its original key and immutable
    # request fingerprint.  The order id is written only after RPC success.
    if quote.handoff_idempotency_key:
        if quote.handoff_idempotency_key != key:
            raise QuoteStateError("quote is already bound to another handoff key")
        if quote.handoff_request_hash != request_hash:
            raise QuoteStateError("handoff key was already used for another quote payload")
        if quote.order_id:
            return {"order_id": quote.order_id, "quote_id": quote.id,
                    "status": "pending_payment", "deduplicated": True,
                    "currency": currency, "total_cents": total}

    if order_authority is None:
        from MAPstore.services.shop_erp.order_client import erp_order_client
        order_authority = erp_order_client
    create = getattr(order_authority, "create_order_from_approved_quote", None)
    if not callable(create) and callable(order_authority):
        # Small unit-test/in-process adapters may expose the RPC as a plain
        # callable; production still uses the typed service client above.
        create = order_authority
    if not callable(create):
        raise QuoteOrderHandoffUnavailable(
            "Order service has no authoritative quote handoff route")
    # The client method accepts the value payload and owns the HTTP boundary;
    # no ERP session is sent to Order in split deployments.
    try:
        result = await create(handoff_payload)
    except HTTPException as exc:
        if exc.status_code < 500:
            raise
        raise QuoteOrderHandoffUnavailable(
            "Order authority is unavailable; quote was not handed off") from exc
    except Exception as exc:
        raise QuoteOrderHandoffUnavailable(
            "Order authority is unavailable; quote was not handed off") from exc
    if not isinstance(result, dict):
        raise QuoteOrderHandoffUnavailable("Order handoff returned an invalid response")
    order_id = str(result.get("order_id") or "").strip()
    if not order_id:
        raise QuoteOrderHandoffUnavailable("Order handoff did not return an order id")
    result_status = str(result.get("status") or "")
    payment_provider = str(result.get("payment_provider") or "")
    if result_status != "pending_payment" or payment_provider != "invoice":
        raise QuoteOrderHandoffUnavailable(
            "Order handoff did not create an unpaid B2B order")
    quote.handoff_idempotency_key = key
    quote.handoff_request_hash = request_hash
    quote.order_id = order_id
    await db.flush()
    return {"order_id": order_id, "quote_id": quote.id,
            "status": result_status,
            "currency": currency, "total_cents": total,
            "deduplicated": bool(result.get("deduplicated", False))}
