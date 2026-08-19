"""二期批次 E · 亚太市场能力：通知 / 会员 / B2B / 支付税务物流。

每个函数都显式声明目标逻辑库（SUPPORT / CATALOG / ORDER），API 层用
``get_db_for`` 传入对应会话；服务层不偷偷跨库。
"""
from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import datetime, timedelta

from sqlalchemy import or_, select

from MAPstore.backend.domain.e1_notifications import (
    NOTIFICATION_CHANNELS, NotificationMessage, NotificationPreference,
    NotificationProvider)
from MAPstore.backend.domain.e2_customers import (
    CUSTOMER_TIERS, CustomerPointsLedger, CustomerProfile,
    CustomerStoreCredit, CustomerSubscription, TIER_BRONZE)
from MAPstore.backend.domain.e3_b2b import B2bPriceTier, B2bQuoteLine, B2bQuoteRequest
from MAPstore.backend.domain.e4_apac import (
    PAYMENT_METHODS, TAX_REGIMES, ApacCarrierRoute, ApacTaxRule,
    PaymentMethod)
from app.infra import db as db_mod
from app.infra.db_bindings import CATALOG, ORDER, SUPPORT
from app.security.secret_box import require_secret_box

log = logging.getLogger("shop_erp.apac_market")

_NOW = datetime.utcnow
_ALLOWED_CREDIT_TERMS = frozenset({0, 15, 30, 45, 60, 90})
_COUNTRY_REGIME = {
    "JP": "jct",
    "AU": "au_gst",
    "SG": "sg_gst",
    "KR": "kr_vat",
    "MY": "my_sst",
}
_DEFAULT_CHANNEL = "email"

APAC_SETUP_SCHEMA = {
    "version": "1",
    "mode": {"type": "string", "enum": ["preview", "apply"]},
    "request_id": {"type": "string", "required": True},
    "properties": {
        "providers": {"type": "array", "item": "notification_provider"},
        "preferences": {"type": "array", "item": "notification_preference"},
        "customer_profiles": {"type": "array", "item": "customer_profile"},
        "price_tiers": {"type": "array", "item": "b2b_price_tier"},
        "payment_methods": {"type": "array", "item": "payment_method"},
        "tax_rules": {"type": "array", "item": "apac_tax_rule"},
        "carrier_routes": {"type": "array", "item": "carrier_route"},
    },
    "secrets": ["providers[].secret"],
    "idempotency": "All entries are tenant-scoped upserts; repeat request_id is safe.",
}


def apac_setup_schema() -> dict:
    """Return the machine-readable setup contract for UI and agents."""
    return APAC_SETUP_SCHEMA.copy()


def validate_apac_setup(config: dict) -> list[str]:
    """Validate the declarative setup payload without touching a database."""
    errors: list[str] = []
    for row in config.get("providers", []):
        if row.get("channel") not in NOTIFICATION_CHANNELS:
            errors.append(f"providers.channel unsupported: {row.get('channel')}")
    for row in config.get("preferences", []):
        if row.get("channel") not in NOTIFICATION_CHANNELS:
            errors.append(f"preferences.channel unsupported: {row.get('channel')}")
    for row in config.get("customer_profiles", []):
        if row.get("tier", TIER_BRONZE) not in CUSTOMER_TIERS:
            errors.append(f"customer_profiles.tier unsupported: {row.get('tier')}")
    for row in config.get("price_tiers", []):
        if int(row.get("min_qty", 0) or 0) < 1:
            errors.append("price_tiers.min_qty must be positive")
        if int(row.get("unit_price_cents", 0) or 0) < 0:
            errors.append("price_tiers.unit_price_cents must be non-negative")
    for row in config.get("payment_methods", []):
        if row.get("code") not in PAYMENT_METHODS:
            errors.append(f"payment_methods.code unsupported: {row.get('code')}")
    for row in config.get("tax_rules", []):
        country = str(row.get("country", "")).upper()
        if country not in _COUNTRY_REGIME:
            errors.append(f"tax_rules.country unsupported: {country}")
        if row.get("regime") not in TAX_REGIMES:
            errors.append(f"tax_rules.regime unsupported: {row.get('regime')}")
        if int(row.get("rate_bps", -1) or -1) < 0:
            errors.append("tax_rules.rate_bps must be non-negative")
    for row in config.get("carrier_routes", []):
        if len(str(row.get("country", ""))) != 2:
            errors.append("carrier_routes.country must be ISO-2")
        if not str(row.get("carrier_code", "")).strip():
            errors.append("carrier_routes.carrier_code is required")
    return errors


async def configure_apac_setup(*, support_db, catalog_db, order_db,
                               tenant_id: str, config: dict,
                               dry_run: bool = False) -> dict:
    """Apply one declarative, repeat-safe E1-E4 setup request."""
    errors = validate_apac_setup(config)
    counts = {
        "providers": len(config.get("providers", [])),
        "preferences": len(config.get("preferences", [])),
        "customer_profiles": len(config.get("customer_profiles", [])),
        "price_tiers": len(config.get("price_tiers", [])),
        "payment_methods": len(config.get("payment_methods", [])),
        "tax_rules": len(config.get("tax_rules", [])),
        "carrier_routes": len(config.get("carrier_routes", [])),
    }
    if errors or dry_run:
        return {"ok": not errors, "mode": "preview", "counts": counts,
                "errors": errors}

    for row in config.get("providers", []):
        await register_provider(
            support_db, tenant_id=tenant_id, code=row["code"],
            channel=row["channel"], display_name=row.get("display_name", ""),
            enabled=row.get("enabled", True), config=row.get("config", {}),
            secret=row.get("secret", ""),
            secret_ciphertext=row.get("secret_ciphertext", ""),
            secret_masked=row.get("secret_masked", ""))
    for row in config.get("preferences", []):
        await set_preference(
            support_db, tenant_id=tenant_id, user_id=row["user_id"],
            channel=row["channel"], enabled=row.get("enabled", True),
            contact_id=row.get("contact_id", ""),
            preferences=row.get("preferences", {}))
    await support_db.commit()

    for row in config.get("customer_profiles", []):
        await get_or_create_profile(
            catalog_db, tenant_id=tenant_id, contact_id=row["contact_id"],
            user_id=row.get("user_id", ""), tier=row.get("tier", TIER_BRONZE))
    for row in config.get("price_tiers", []):
        await upsert_price_tier(
            catalog_db, tenant_id=tenant_id, product_id=row.get("product_id", ""),
            variant_id=row.get("variant_id", ""), name=row.get("name", ""),
            min_qty=row["min_qty"], unit_price_cents=row["unit_price_cents"],
            currency=row.get("currency", "USD"), active=row.get("active", True))
    for row in config.get("carrier_routes", []):
        await upsert_carrier_route(
            catalog_db, tenant_id=tenant_id, country=row["country"],
            carrier_code=row["carrier_code"],
            service_level=row.get("service_level", "standard"),
            priority=row.get("priority", 100),
            cod_supported=row.get("cod_supported", False),
            active=row.get("active", True), config=row.get("config", {}))
    await catalog_db.commit()

    for row in config.get("payment_methods", []):
        await register_payment_method(
            order_db, tenant_id=tenant_id, code=row["code"],
            display_name=row.get("display_name", ""), kind=row.get("kind", "wallet"),
            countries=row.get("countries", []), currencies=row.get("currencies", []),
            cod=row.get("cod", False), enabled=row.get("enabled", True),
            config=row.get("config", {}))
    for row in config.get("tax_rules", []):
        await upsert_apac_tax_rule(
            order_db, tenant_id=tenant_id, country=row["country"],
            regime=row["regime"], rate_bps=row["rate_bps"],
            de_minimis_cents=row.get("de_minimis_cents", 0),
            registration_threshold_cents=row.get("registration_threshold_cents", 0),
            reverse_charge=row.get("reverse_charge", False),
            invoice_required=row.get("invoice_required", False),
            active=row.get("active", True), notes=row.get("notes", ""))
    await order_db.commit()
    return {"ok": True, "mode": "apply", "counts": counts, "errors": []}


def _uid() -> str:
    return str(uuid.uuid4())


def _quote_no() -> str:
    return f"Q-{uuid.uuid4().hex[:12].upper()}"


def _dt(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(
        tzinfo=None)


# ============================ E1 · 通知 ============================
async def register_provider(db, *, tenant_id: str, code: str,
                            channel: str, display_name: str = "",
                            enabled: bool = True, config: dict | None = None,
                            secret: str = "",
                            secret_ciphertext: str = "",
                            secret_masked: str = "") -> NotificationProvider:
    if channel not in NOTIFICATION_CHANNELS:
        raise ValueError(f"unknown notification channel: {channel}")
    row = await db.scalar(select(NotificationProvider).where(
        NotificationProvider.tenant_id == tenant_id,
        NotificationProvider.code == code))
    if row is None:
        row = NotificationProvider(tenant_id=tenant_id, code=code,
                                   channel=channel)
        db.add(row)
    row.channel = channel
    row.display_name = display_name
    row.enabled = enabled
    row.config = config or {}
    if secret:
        secret_ciphertext = require_secret_box().encrypt(secret)
        secret_masked = secret[:4] + "••••" + secret[-4:]
    if secret_ciphertext:
        row.secret_ciphertext = secret_ciphertext
        row.secret_masked = secret_masked or (code[-4:] if code else "")
    await db.flush()
    return row


async def set_preference(db, *, tenant_id: str, user_id: str,
                         channel: str, enabled: bool = True,
                         contact_id: str = "",
                         preferences: dict | None = None) -> NotificationPreference:
    if channel not in NOTIFICATION_CHANNELS:
        raise ValueError(f"unknown notification channel: {channel}")
    row = await db.scalar(select(NotificationPreference).where(
        NotificationPreference.tenant_id == tenant_id,
        NotificationPreference.user_id == user_id,
        NotificationPreference.channel == channel))
    if row is None:
        row = NotificationPreference(tenant_id=tenant_id, user_id=user_id,
                                     channel=channel, contact_id=contact_id)
        db.add(row)
    row.enabled = enabled
    row.contact_id = contact_id or row.contact_id
    row.preferences = preferences or {}
    await db.flush()
    return row


async def _preferred_channels(db, *, tenant_id: str, user_id: str,
                              contact_id: str = "") -> list[str]:
    cond = NotificationPreference.tenant_id == tenant_id
    if user_id:
        cond = cond & (NotificationPreference.user_id == user_id)
    elif contact_id:
        cond = cond & (NotificationPreference.contact_id == contact_id)
    else:
        return [_DEFAULT_CHANNEL]
    rows = (await db.scalars(select(NotificationPreference).where(cond))).all()
    enabled = [r.channel for r in rows if r.enabled]
    return enabled or [_DEFAULT_CHANNEL]


async def _provider_for_channel(db, *, tenant_id: str, channel: str):
    return await db.scalar(select(NotificationProvider).where(
        NotificationProvider.tenant_id == tenant_id,
        NotificationProvider.channel == channel,
        NotificationProvider.enabled.is_(True)).limit(1))


async def enqueue_notification(db, *, tenant_id: str, user_id: str = "",
                               contact_id: str = "", recipient: str = "",
                               subject: str = "", body: str = "",
                               idempotency_key: str = "",
                               payload: dict | None = None,
                               channel: str = "") -> list[NotificationMessage]:
    key = idempotency_key or f"ntf:{_uid()}"
    # 幂等键在通道内唯一（约束是 tenant_id+idempotency_key+channel），
    # 不是整个事件唯一——已有的通道跳过，缺的通道补上，而不是「有任何一行
    # 就整批短路」。否则某通道首次 flush 失败后重试，会把其余通道永久
    # 漏发（B-E-1）。
    existing = list((await db.scalars(select(NotificationMessage).where(
        NotificationMessage.tenant_id == tenant_id,
        NotificationMessage.idempotency_key == key))).all())
    existing_channels = {m.channel for m in existing}

    if channel:
        if channel not in NOTIFICATION_CHANNELS:
            raise ValueError(f"unsupported notification channel: {channel}")
        channels = [channel]
    else:
        channels = await _preferred_channels(
            db, tenant_id=tenant_id, user_id=user_id, contact_id=contact_id)
    messages: list[NotificationMessage] = list(existing)
    for channel in channels:
        if channel in existing_channels:
            continue
        provider = await _provider_for_channel(
            db, tenant_id=tenant_id, channel=channel)
        if provider is None:
            continue
        msg = NotificationMessage(
            tenant_id=tenant_id, provider_id=provider.id, channel=channel,
            recipient=recipient, subject=subject, body=body,
            payload=payload or {}, idempotency_key=key)
        db.add(msg)
        messages.append(msg)
    await db.flush()
    return messages


async def _deliver(message: NotificationMessage) -> tuple[bool, str]:
    # 不接真实 LINE/WhatsApp 网关：通道骨架可插拔，email 后续接 mailer。
    if message.recipient == "fail@example.com":
        return False, "simulated delivery failure"
    return True, ""


async def dispatch_pending(db, *, limit: int = 100) -> int:
    """发送 pending/failed 且已到重试时间的消息；返回本次处理条数。"""
    now = _NOW()
    rows = (await db.scalars(select(NotificationMessage).where(
        NotificationMessage.status.in_(["pending", "failed"]),
        NotificationMessage.attempts < NotificationMessage.max_attempts,
        or_(NotificationMessage.next_retry_at.is_(None),
            NotificationMessage.next_retry_at <= now))
        .order_by(NotificationMessage.created_at).limit(limit))).all()
    handled = 0
    for msg in rows:
        msg.attempts += 1
        ok, error = await _deliver(msg)
        if ok:
            msg.status = "sent"
            msg.sent_at = now
            msg.last_error = ""
            msg.next_retry_at = None
        elif msg.attempts >= msg.max_attempts:
            msg.status = "dead"
            msg.last_error = error
            msg.next_retry_at = None
        else:
            msg.status = "failed"
            msg.last_error = error
            msg.next_retry_at = now + timedelta(
                seconds=min(3600, 2 ** min(msg.attempts, 10)))
        handled += 1
    await db.flush()
    return handled


async def dispatch_due_notifications(*, limit: int = 100) -> int:
    async with db_mod.session_for(SUPPORT) as db:
        return await dispatch_pending(db, limit=limit)


async def notification_dispatch_loop() -> None:
    while True:
        try:
            await dispatch_due_notifications()
        except Exception:  # noqa: BLE001
            log.exception("apac notification dispatch loop failed")
        await asyncio.sleep(5)


# ============================ E2 · 会员 ============================
async def get_or_create_profile(db, *, tenant_id: str, contact_id: str,
                                user_id: str = "",
                                tier: str = TIER_BRONZE) -> CustomerProfile:
    if tier not in CUSTOMER_TIERS:
        raise ValueError(f"unknown customer tier: {tier}")
    row = await db.scalar(select(CustomerProfile).where(
        CustomerProfile.tenant_id == tenant_id,
        CustomerProfile.contact_id == contact_id))
    if row is None:
        row = CustomerProfile(tenant_id=tenant_id, contact_id=contact_id,
                              user_id=user_id, tier=tier)
        db.add(row)
        await db.flush()
    return row


async def adjust_points(db, *, tenant_id: str, contact_id: str, delta: int,
                        reason: str = "", ref_id: str = "",
                        idempotency_key: str = "") -> CustomerProfile:
    if not idempotency_key:
        raise ValueError("idempotency_key is required")
    existing = await db.scalar(select(CustomerPointsLedger).where(
        CustomerPointsLedger.tenant_id == tenant_id,
        CustomerPointsLedger.idempotency_key == idempotency_key))
    if existing:
        return await db.get(CustomerProfile, existing.profile_id)
    profile = await get_or_create_profile(db, tenant_id=tenant_id,
                                          contact_id=contact_id)
    if profile.points_balance + delta < 0:
        raise ValueError("insufficient points balance")
    profile.points_balance += delta
    db.add(CustomerPointsLedger(
        tenant_id=tenant_id, profile_id=profile.id, delta=delta,
        balance_after=profile.points_balance, reason=reason, ref_id=ref_id,
        idempotency_key=idempotency_key))
    await db.flush()
    return profile


async def adjust_store_credit(db, *, tenant_id: str, contact_id: str,
                              amount_cents: int, reason: str = "",
                              ref_id: str = "",
                              idempotency_key: str = "") -> CustomerProfile:
    if not idempotency_key:
        raise ValueError("idempotency_key is required")
    existing = await db.scalar(select(CustomerStoreCredit).where(
        CustomerStoreCredit.tenant_id == tenant_id,
        CustomerStoreCredit.idempotency_key == idempotency_key))
    if existing:
        return await db.get(CustomerProfile, existing.profile_id)
    profile = await get_or_create_profile(db, tenant_id=tenant_id,
                                          contact_id=contact_id)
    if profile.store_credit_cents + amount_cents < 0:
        raise ValueError("insufficient store credit")
    profile.store_credit_cents += amount_cents
    db.add(CustomerStoreCredit(
        tenant_id=tenant_id, profile_id=profile.id, amount_cents=amount_cents,
        balance_after_cents=profile.store_credit_cents, reason=reason,
        ref_id=ref_id, idempotency_key=idempotency_key))
    await db.flush()
    return profile


_SUB_ALLOWED = {
    "active": {"pause", "cancel", "expire", "bill"},
    "paused": {"resume", "cancel"},
    "cancelled": set(),
    "expired": set(),
}


async def create_subscription(db, *, tenant_id: str, contact_id: str,
                              product_id: str, variant_id: str = "",
                              quantity: int = 1, interval: str = "month",
                              next_billing_at: datetime | None = None) -> CustomerSubscription:
    profile = await get_or_create_profile(db, tenant_id=tenant_id,
                                          contact_id=contact_id)
    row = CustomerSubscription(
        tenant_id=tenant_id, profile_id=profile.id, product_id=product_id,
        variant_id=variant_id, quantity=quantity, interval=interval,
        next_billing_at=next_billing_at)
    db.add(row)
    await db.flush()
    return row


async def transition_subscription(db, *, subscription_id: str, action: str,
                                  now: datetime | None = None) -> CustomerSubscription:
    row = await db.get(CustomerSubscription, subscription_id)
    if row is None:
        raise ValueError("subscription not found")
    if action not in _SUB_ALLOWED.get(row.status, set()):
        raise ValueError(
            f"invalid subscription transition {row.status} -> {action}")
    now = now or _NOW()
    if action == "pause":
        row.status = "paused"
    elif action == "resume":
        row.status = "active"
    elif action == "cancel":
        row.status = "cancelled"
        row.cancelled_at = now
    elif action == "expire":
        row.status = "expired"
    elif action == "bill":
        row.last_billed_at = now
        row.next_billing_at = now + timedelta(days=30)
    await db.flush()
    return row


# ============================ E3 · B2B ============================
async def upsert_price_tier(db, *, tenant_id: str, product_id: str = "",
                            variant_id: str = "", name: str = "", min_qty: int = 1,
                            unit_price_cents: int = 0, currency: str = "USD",
                            active: bool = True) -> B2bPriceTier:
    if min_qty < 1:
        raise ValueError("min_qty must be positive")
    row = await db.scalar(select(B2bPriceTier).where(
        B2bPriceTier.tenant_id == tenant_id,
        B2bPriceTier.product_id == product_id,
        B2bPriceTier.min_qty == min_qty))
    if row is None:
        row = B2bPriceTier(tenant_id=tenant_id, product_id=product_id,
                           min_qty=min_qty)
        db.add(row)
    row.variant_id = variant_id
    row.name = name
    row.unit_price_cents = unit_price_cents
    row.currency = currency
    row.active = active
    await db.flush()
    return row


async def resolve_price_tier(db, *, tenant_id: str, product_id: str,
                             qty: int, default_price_cents: int = 0):
    rows = (await db.scalars(select(B2bPriceTier).where(
        B2bPriceTier.tenant_id == tenant_id,
        B2bPriceTier.active.is_(True),
        B2bPriceTier.product_id.in_([product_id, ""]),
        B2bPriceTier.min_qty <= qty)
        .order_by(B2bPriceTier.product_id.desc(),
                  B2bPriceTier.min_qty.desc()))).all()
    if rows:
        return rows[0], rows[0].unit_price_cents
    if default_price_cents <= 0:
        raise ValueError(f"no price tier for product {product_id} at qty {qty}")
    return None, default_price_cents


async def create_quote(db, *, tenant_id: str, contact_id: str, lines: list[dict],
                       currency: str = "USD", credit_terms_days: int = 0,
                       moq: int = 1, requested_by: str = "",
                       notes: str = "",
                       expires_at: datetime | None = None) -> B2bQuoteRequest:
    if moq < 1:
        raise ValueError("moq must be positive")
    if credit_terms_days not in _ALLOWED_CREDIT_TERMS:
        raise ValueError(f"invalid credit_terms_days: {credit_terms_days}")
    if not lines:
        raise ValueError("quote must have at least one line")

    quote = B2bQuoteRequest(
        tenant_id=tenant_id, contact_id=contact_id, quote_no=_quote_no(),
        currency=currency, credit_terms_days=credit_terms_days, moq=moq,
        notes=notes, requested_by=requested_by, expires_at=expires_at)
    db.add(quote)
    await db.flush()

    subtotal = 0
    for item in lines:
        qty = int(item["qty"])
        if qty < moq:
            raise ValueError(f"line qty {qty} is below MOQ {moq}")
        _, unit_price = await resolve_price_tier(
            db, tenant_id=tenant_id, product_id=item["product_id"], qty=qty,
            default_price_cents=int(item.get("unit_price_cents", 0) or 0))
        line_total = qty * unit_price
        subtotal += line_total
        db.add(B2bQuoteLine(
            tenant_id=tenant_id, quote_id=quote.id,
            product_id=item["product_id"],
            variant_id=item.get("variant_id", ""), qty=qty,
            unit_price_cents=unit_price, line_total_cents=line_total))
    quote.subtotal_cents = subtotal
    quote.total_cents = subtotal - quote.discount_cents + quote.tax_cents
    await db.flush()
    return quote


async def submit_quote(db, *, quote_id: str) -> B2bQuoteRequest:
    row = await db.get(B2bQuoteRequest, quote_id)
    if row is None:
        raise ValueError("quote not found")
    if row.status != "draft":
        raise ValueError(f"cannot submit quote in {row.status}")
    row.status = "submitted"
    await db.flush()
    return row


async def approve_quote(db, *, quote_id: str, approved_by: str = "",
                        now: datetime | None = None) -> B2bQuoteRequest:
    row = await db.get(B2bQuoteRequest, quote_id)
    if row is None:
        raise ValueError("quote not found")
    if row.status != "submitted":
        raise ValueError(f"cannot approve quote in {row.status}")
    row.status = "approved"
    row.approved_by = approved_by
    row.approved_at = now or _NOW()
    await db.flush()
    return row


async def decline_quote(db, *, quote_id: str) -> B2bQuoteRequest:
    row = await db.get(B2bQuoteRequest, quote_id)
    if row is None:
        raise ValueError("quote not found")
    if row.status != "submitted":
        raise ValueError(f"cannot decline quote in {row.status}")
    row.status = "declined"
    await db.flush()
    return row


async def expire_quotes(db, *, tenant_id: str = "",
                        now: datetime | None = None) -> int:
    now = now or _NOW()
    stmt = select(B2bQuoteRequest).where(
        B2bQuoteRequest.status == "submitted",
        B2bQuoteRequest.expires_at.is_not(None),
        B2bQuoteRequest.expires_at < now)
    if tenant_id:
        stmt = stmt.where(B2bQuoteRequest.tenant_id == tenant_id)
    rows = (await db.scalars(stmt)).all()
    for row in rows:
        row.status = "expired"
    await db.flush()
    return len(rows)


# ============================ E4 · 亚太支付税务物流 ============================
async def register_payment_method(db, *, tenant_id: str, code: str,
                                  display_name: str = "", kind: str = "wallet",
                                  countries: list[str] | None = None,
                                  currencies: list[str] | None = None,
                                  cod: bool = False, enabled: bool = True,
                                  config: dict | None = None) -> PaymentMethod:
    if code not in PAYMENT_METHODS:
        raise ValueError(f"unknown payment method: {code}")
    row = await db.scalar(select(PaymentMethod).where(
        PaymentMethod.tenant_id == tenant_id,
        PaymentMethod.code == code))
    if row is None:
        row = PaymentMethod(tenant_id=tenant_id, code=code)
        db.add(row)
    row.display_name = display_name or code
    row.kind = kind
    row.countries = countries or []
    row.currencies = currencies or []
    row.cod = cod
    row.enabled = enabled
    row.config = config or {}
    await db.flush()
    return row


async def list_payment_methods(db, *, tenant_id: str, country: str = "",
                               currency: str = "",
                               cod: bool | None = None) -> list[PaymentMethod]:
    stmt = select(PaymentMethod).where(
        PaymentMethod.tenant_id == tenant_id,
        PaymentMethod.enabled.is_(True))
    if cod is not None:
        stmt = stmt.where(PaymentMethod.cod.is_(cod))
    rows = (await db.scalars(stmt)).all()
    out = []
    for row in rows:
        if country and row.countries and country not in row.countries:
            continue
        if currency and row.currencies and currency not in row.currencies:
            continue
        out.append(row)
    return out


async def upsert_apac_tax_rule(db, *, tenant_id: str, country: str,
                               regime: str, rate_bps: int,
                               de_minimis_cents: int = 0,
                               registration_threshold_cents: int = 0,
                               reverse_charge: bool = False,
                               invoice_required: bool = False,
                               active: bool = True,
                               notes: str = "") -> ApacTaxRule:
    country = country.upper()
    if regime not in TAX_REGIMES:
        raise ValueError(f"unknown tax regime: {regime}")
    if rate_bps < 0:
        raise ValueError("rate_bps must be non-negative")
    row = await db.scalar(select(ApacTaxRule).where(
        ApacTaxRule.tenant_id == tenant_id, ApacTaxRule.country == country,
        ApacTaxRule.regime == regime))
    if row is None:
        row = ApacTaxRule(tenant_id=tenant_id, country=country, regime=regime)
        db.add(row)
    row.rate_bps = rate_bps
    row.de_minimis_cents = de_minimis_cents
    row.registration_threshold_cents = registration_threshold_cents
    row.reverse_charge = reverse_charge
    row.invoice_required = invoice_required
    row.active = active
    row.notes = notes
    await db.flush()
    return row


def _regime_for_country(country: str) -> str:
    regime = _COUNTRY_REGIME.get(country.upper(), "")
    if not regime:
        raise ValueError(f"unsupported APAC tax country: {country}")
    return regime


async def effective_tax_rate(db, *, tenant_id: str, country: str,
                             amount_cents: int = 0,
                             at: datetime | None = None) -> int:
    regime = _regime_for_country(country)
    at = at or _NOW()
    rows = (await db.scalars(select(ApacTaxRule).where(
        ApacTaxRule.tenant_id == tenant_id,
        ApacTaxRule.country == country.upper(),
        ApacTaxRule.regime == regime,
        ApacTaxRule.active.is_(True),
        or_(ApacTaxRule.effective_from.is_(None),
            ApacTaxRule.effective_from <= at),
        or_(ApacTaxRule.effective_to.is_(None),
            ApacTaxRule.effective_to >= at)).order_by(
                ApacTaxRule.effective_from.desc().nulls_last()))).all()
    rule = rows[0] if rows else None
    if rule is None:
        return 0
    if rule.de_minimis_cents and amount_cents < rule.de_minimis_cents:
        return 0
    return rule.rate_bps


async def tax_due_cents(db, *, tenant_id: str, country: str,
                        amount_cents: int, at: datetime | None = None) -> int:
    rate_bps = await effective_tax_rate(
        db, tenant_id=tenant_id, country=country, amount_cents=amount_cents,
        at=at)
    return int(round(amount_cents * rate_bps / 10000))


async def upsert_carrier_route(db, *, tenant_id: str, country: str,
                               carrier_code: str,
                               service_level: str = "standard",
                               priority: int = 100, cod_supported: bool = False,
                               active: bool = True,
                               config: dict | None = None) -> ApacCarrierRoute:
    country = country.upper()
    row = await db.scalar(select(ApacCarrierRoute).where(
        ApacCarrierRoute.tenant_id == tenant_id,
        ApacCarrierRoute.country == country,
        ApacCarrierRoute.carrier_code == carrier_code,
        ApacCarrierRoute.service_level == service_level))
    if row is None:
        row = ApacCarrierRoute(tenant_id=tenant_id, country=country,
                               carrier_code=carrier_code,
                               service_level=service_level)
        db.add(row)
    row.priority = priority
    row.cod_supported = cod_supported
    row.active = active
    row.config = config or {}
    await db.flush()
    return row


async def route_carrier(db, *, tenant_id: str, country: str,
                        cod: bool = False) -> list[ApacCarrierRoute]:
    stmt = select(ApacCarrierRoute).where(
        ApacCarrierRoute.tenant_id == tenant_id,
        ApacCarrierRoute.country == country.upper(),
        ApacCarrierRoute.active.is_(True)).order_by(
            ApacCarrierRoute.priority, ApacCarrierRoute.carrier_code)
    rows = (await db.scalars(stmt)).all()
    if cod:
        rows = [r for r in rows if r.cod_supported]
    return rows
