"""二期批次 E · 亚太市场能力：通知 / 会员 / B2B / 支付税务物流。

每个函数都显式声明目标逻辑库（SUPPORT / CATALOG / ORDER），API 层用
``get_db_for`` 传入对应会话；服务层不偷偷跨库。
"""
from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import re
import secrets
import smtplib
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import parsedate_to_datetime
from types import SimpleNamespace
from urllib.parse import urlsplit
from typing import Any, Protocol

import httpx
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError

from MAPstore.backend.domain.e1_notifications import (
    NOTIFICATION_CHANNELS, NotificationMessage, NotificationPreference,
    NotificationProvider)
from MAPstore.backend.domain.e2_customers import (
    CUSTOMER_TIERS, CustomerPointsLedger, CustomerProfile,
    CustomerStoreCredit, CustomerSubscription, TIER_BRONZE)
from MAPstore.backend.domain.e3_b2b import B2bPriceTier, B2bQuoteLine, B2bQuoteRequest
from MAPstore.backend.domain.e4_apac import (PAYMENT_METHODS, TAX_REGIMES,
                                              ApacCarrierRoute,
                                              ApacSetupRequest)
from thor_platform import db as db_mod
from MAPstore.core.db_bindings import ERP
from thor_platform.config import settings
from thor.security.mailer import MailNotConfigured, send_email
from thor.security.secret_box import SecretBoxError
from MAPstore.services.shop_erp.order_client import ErpOrderClient
from MAPstore.services.shop_erp.membership_b2b import require_active_contact
from thor.security.secret_box import require_secret_box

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
_APAC_COUNTRIES = frozenset(_COUNTRY_REGIME) | {"IN"}
_ISO2_RE = re.compile(r"^[A-Z]{2}$")
_ISO3_RE = re.compile(r"^[A-Z]{3}$")
_TENANT_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,35}$")
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")
_PAYMENT_KINDS = frozenset({"wallet", "bank", "redirect", "cash", "online"})
_MAX_TAX_RATE_BPS = 10_000
_DDP = "DDP"
_DDU = "DDU"
_DAP = "DAP"
_SETUP_CLAIM_LEASE = timedelta(minutes=10)
_SENSITIVE_CONFIG_KEYS = frozenset({
    "access_token", "api_key", "authorization",
    "client_secret", "password", "private_key", "secret", "token",
})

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
    "idempotency": (
        "HTTP apply requires request_id; repeated request_id replays the "
        "stored result, while entries remain tenant-scoped upserts."),
    "authority": {
        "payment_methods": "registry_only_until_order_payment_provider_is_bound",
        "tax_rules": "operator_configured_unverified_rate; no authority connector",
        "carrier_routes": "automatic_selection_requires_a_registered_enabled_adapter",
        "default_incoterm": "DDU",
    },
}


def apac_setup_schema() -> dict:
    """Return the machine-readable setup contract for UI and agents."""
    return APAC_SETUP_SCHEMA.copy()


def _require_tenant_id(tenant_id: str) -> str:
    """Reject empty/control-character tenant identifiers at the service edge.

    The HTTP auth dependency supplies the tenant for normal requests, but the
    service functions are also called by workers and tests.  Persisting an
    empty or malformed tenant would make the tenant predicate ineffective and
    is not a safe compatibility fallback.
    """
    value = str(tenant_id or "").strip()
    if not _TENANT_ID_RE.fullmatch(value):
        raise ValueError("tenant_id is required")
    return value


def _normalise_country(value: str, *, apac_only: bool = False) -> str:
    country = str(value or "").strip().upper()
    if not _ISO2_RE.fullmatch(country):
        raise ValueError("country must be an ISO-2 code")
    if apac_only and country not in _APAC_COUNTRIES:
        raise ValueError(f"unsupported APAC country: {country}")
    return country


def _normalise_country_list(values: list[str] | None) -> list[str]:
    result: list[str] = []
    for value in values or []:
        country = _normalise_country(value)
        if country not in result:
            result.append(country)
    return result


def _normalise_currency_list(values: list[str] | None) -> list[str]:
    result: list[str] = []
    for value in values or []:
        currency = str(value or "").strip().upper()
        if not _ISO3_RE.fullmatch(currency):
            raise ValueError("currencies must use ISO-4217 alpha-3 codes")
        if currency not in result:
            result.append(currency)
    return result


def _setup_int(value: Any, *, default: int | None = None) -> int:
    """Parse setup amounts without truncating booleans or fractional floats."""
    if value is None and default is not None:
        return default
    if isinstance(value, bool):
        raise ValueError("amounts/rates must be integers")
    if isinstance(value, int):
        return value
    if isinstance(value, str) and re.fullmatch(r"[+-]?\d+", value.strip()):
        return int(value)
    raise ValueError("amounts/rates must be integers")


def _carrier_integration_status(carrier_code: str) -> tuple[bool, str]:
    """Return whether the existing real adapter can service this route.

    Unknown carriers remain storable as an explicit manual route for legacy
    operations, but callers selecting an automatic route must never mistake
    that declaration for a carrier API integration.
    """
    from MAPstore.backend.platform_services.carriers import get_carrier_adapter

    try:
        adapter = get_carrier_adapter(carrier_code)
    except Exception:  # noqa: BLE001 - adapter discovery must fail closed
        return False, "adapter_unavailable"
    if adapter is None:
        return False, "manual_only"
    if not bool(getattr(adapter, "enabled", False)):
        return False, "credentials_unavailable"
    return True, "integrated"


def _payment_method_static_status(code: str, *, cod: bool,
                                  config: dict | None) -> str:
    """Reject declarations that cannot be routed before calling Order.

    Actual provider selection lives in the Order service.  This helper only
    validates fields that are local to the registry; it never instantiates a
    provider or uses an ERP-side credential guess.
    """
    cfg = config or {}
    if code == "cod" or cod:
        return "cod_settlement_not_implemented"
    provider_name = str(cfg.get("provider") or "").strip().lower()
    provider_method = str(cfg.get("provider_method") or code).strip().lower()
    if not provider_name:
        return "provider_not_bound"
    # Checkout exposes the registry's code, not an ERP-only alias.  Reject an
    # alias up front instead of showing a wallet that the buyer cannot select.
    if provider_method != code:
        return "provider_method_alias_unsupported"
    return ""


async def _order_payment_method_status(*, tenant_id: str, code: str,
                                       countries: list[str], currencies: list[str],
                                       cod: bool, enabled: bool,
                                       config: dict, db) -> tuple[bool, str]:
    """Get the payment verdict from Order's live channel-routing authority."""
    if not enabled:
        return False, "disabled"
    static_error = _payment_method_static_status(code, cod=cod, config=config)
    if static_error:
        return False, static_error
    # One saved declaration may cover several markets, but it must be checked
    # per market.  A write response without a single route therefore makes no
    # broad availability claim; the list endpoint checks each selected route.
    if len(countries) != 1 or len(currencies) != 1:
        return False, "route_scope_required"
    try:
        rows = await ErpOrderClient().payment_method_availability(
            tenant_id, country=countries[0], currency=currencies[0], cod=cod,
            db=db)
    except Exception:  # saved configuration remains visible, but unavailable
        log.warning("order payment route check failed tenant=%s code=%s",
                    tenant_id, code, exc_info=True)
        return False, "order_route_unavailable"
    row = next((item for item in rows if item.get("code") == code), None)
    if row is None:
        return False, "order_route_unavailable"
    return bool(row.get("available")), str(
        row.get("availability") or "order_route_unavailable")


def validate_apac_setup(config: dict) -> list[str]:
    """Validate the declarative setup payload without touching a database."""
    errors: list[str] = []
    if not isinstance(config, dict):
        return ["setup config must be an object"]
    for section in ("providers", "preferences", "customer_profiles",
                    "price_tiers", "payment_methods", "tax_rules",
                    "carrier_routes"):
        if not isinstance(config.get(section, []), list):
            errors.append(f"{section} must be an array")
    if errors:
        return errors
    for row in config.get("providers", []):
        if not isinstance(row, dict):
            errors.append("providers entries must be objects")
            continue
        if str(row.get("channel") or "") not in NOTIFICATION_CHANNELS:
            errors.append(f"providers.channel unsupported: {row.get('channel')}")
        if not isinstance(row.get("config", {}), dict):
            errors.append("providers.config must be an object")
        else:
            try:
                _reject_sensitive_config(row.get("config") or {},
                                         path="provider.config")
            except ValueError as exc:
                errors.append(f"providers invalid: {exc}")
    for row in config.get("preferences", []):
        if not isinstance(row, dict):
            errors.append("preferences entries must be objects")
            continue
        if str(row.get("channel") or "") not in NOTIFICATION_CHANNELS:
            errors.append(f"preferences.channel unsupported: {row.get('channel')}")
    for row in config.get("customer_profiles", []):
        if not isinstance(row, dict):
            errors.append("customer_profiles entries must be objects")
            continue
        tier = str(row.get("tier", TIER_BRONZE) or "")
        if tier not in CUSTOMER_TIERS:
            errors.append(f"customer_profiles.tier unsupported: {row.get('tier')}")
    for row in config.get("price_tiers", []):
        if not isinstance(row, dict):
            errors.append("price_tiers entries must be objects")
            continue
        try:
            min_qty = _setup_int(row.get("min_qty"), default=0)
            unit_price = _setup_int(row.get("unit_price_cents"), default=0)
        except ValueError:
            errors.append("price_tiers quantities/prices must be integers")
            continue
        if min_qty < 1:
            errors.append("price_tiers.min_qty must be positive")
        if unit_price < 0:
            errors.append("price_tiers.unit_price_cents must be non-negative")
    for row in config.get("payment_methods", []):
        if not isinstance(row, dict):
            errors.append("payment_methods entries must be objects")
            continue
        code = str(row.get("code") or "").strip().lower()
        if code not in PAYMENT_METHODS:
            errors.append(f"payment_methods.code unsupported: {row.get('code')}")
        kind = str(row.get("kind") or "wallet").strip().lower()
        if kind not in _PAYMENT_KINDS:
            errors.append(f"payment_methods.kind unsupported: {row.get('kind')}")
        try:
            if not isinstance(row.get("config", {}), dict):
                raise ValueError("payment method config must be an object")
            _normalise_country_list(row.get("countries"))
            _normalise_currency_list(row.get("currencies"))
            _reject_sensitive_config(row.get("config") or {},
                                     path="payment_method.config")
        except (TypeError, ValueError) as exc:
            errors.append(f"payment_methods invalid: {exc}")
    for row in config.get("tax_rules", []):
        if not isinstance(row, dict):
            errors.append("tax_rules entries must be objects")
            continue
        country = str(row.get("country", "") or "").strip().upper()
        regime = str(row.get("regime", "") or "").strip().lower()
        if country not in _COUNTRY_REGIME:
            errors.append(f"tax_rules.country unsupported: {country}")
        if regime not in TAX_REGIMES:
            errors.append(f"tax_rules.regime unsupported: {row.get('regime')}")
        elif _COUNTRY_REGIME.get(country) != regime:
            errors.append(f"tax_rules.regime does not match country: {country}")
        try:
            rate_raw = row.get("rate_bps", -1)
            rate_bps = _setup_int(rate_raw)
            de_minimis = _setup_int(row.get("de_minimis_cents"), default=0)
            registration_threshold = _setup_int(
                row.get("registration_threshold_cents"), default=0)
        except ValueError:
            errors.append("tax_rules amounts/rates must be integers")
            continue
        if rate_bps < 0 or rate_bps > _MAX_TAX_RATE_BPS:
            errors.append("tax_rules.rate_bps must be between 0 and 10000")
        if de_minimis < 0 or registration_threshold < 0:
            errors.append("tax_rules thresholds must be non-negative")
        try:
            effective_from = _dt(row.get("effective_from"))
            effective_to = _dt(row.get("effective_to"))
            if effective_from and effective_to and effective_to <= effective_from:
                errors.append("tax_rules.effective_to must be after effective_from")
        except (TypeError, ValueError, OverflowError):
            errors.append("tax_rules effective window must be ISO timestamps")
    for row in config.get("carrier_routes", []):
        if not isinstance(row, dict):
            errors.append("carrier_routes entries must be objects")
            continue
        try:
            _normalise_country(row.get("country", ""), apac_only=True)
            carrier_code = str(row.get("carrier_code") or "").strip().lower()
            if not re.fullmatch(r"[a-z0-9][a-z0-9:_-]{0,31}", carrier_code):
                raise ValueError("carrier_code must be a safe provider identifier")
            service_level = str(row.get("service_level") or "standard").strip().lower()
            if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", service_level):
                raise ValueError("service_level must be a safe identifier")
            priority = _setup_int(row.get("priority"), default=100)
            if not 0 <= priority <= 1_000_000:
                raise ValueError("priority must be between 0 and 1000000")
            if not isinstance(row.get("config", {}), dict):
                raise ValueError("carrier route config must be an object")
            _reject_sensitive_config(row.get("config") or {},
                                     path="carrier_route.config")
        except (TypeError, ValueError) as exc:
            errors.append(f"carrier_routes invalid: {exc}")
        if not str(row.get("carrier_code", "")).strip():
            errors.append("carrier_routes.carrier_code is required")
    return errors


def _setup_request_hash(config: dict) -> str:
    """Fingerprint business configuration, excluding transport-only fields."""
    payload = {key: value for key, value in config.items()
               if key not in {"mode", "request_id"}}
    encoded = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=False, default=str).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


async def _claim_setup_request(db, *, tenant_id: str, request_id: str,
                               request_hash: str) -> tuple[
                                   ApacSetupRequest, dict | None]:
    """Claim/replay a durable apply request at the ERP authority.

    Setup crosses three physical databases, so the claim is a small durable
    lease rather than a transaction around the whole operation.  A live lease
    returns an in-progress conflict (never a second side-effecting runner);
    an expired lease is safely recoverable because every section is a scoped
    upsert.  The unique key plus the IntegrityError retry closes the insert
    race between two first-time callers.
    """
    if not request_id or not _REQUEST_ID_RE.fullmatch(request_id):
        raise ValueError("request_id is required and must be safe")
    now = _NOW()
    claim_token = secrets.token_urlsafe(32)[:64]
    stmt = (select(ApacSetupRequest).where(
        ApacSetupRequest.tenant_id == tenant_id,
        ApacSetupRequest.request_id == request_id).with_for_update())
    row = await db.scalar(stmt)
    if row is None:
        row = ApacSetupRequest(
            tenant_id=tenant_id, request_id=request_id,
            request_hash=request_hash, status="running",
            claim_token=claim_token,
            lease_expires_at=now + _SETUP_CLAIM_LEASE, result={})
        db.add(row)
        try:
            await db.flush()
        except IntegrityError:
            # Another worker won the unique insert.  Roll back only this
            # claim attempt, then inspect the committed winner below.
            await db.rollback()
            row = await db.scalar(stmt)
        else:
            # Cross-database setup cannot be one transaction.  Commit the
            # lease before side effects so a retry sees the reservation.
            await db.commit()
            return row, None

    if row is None:
        # A concurrent transaction may not be visible until its commit.  The
        # caller can safely retry the same request rather than execute twice.
        raise ValueError("setup request claim is racing; retry request")
    if not secrets.compare_digest(row.request_hash or "", request_hash):
        raise ValueError("request_id was already used for another setup")
    if row.status == "applied":
        if isinstance(row.result, dict):
            return row, dict(row.result)
        raise ValueError("setup request has no stored result")
    if row.status not in {"pending", "running"}:
        raise ValueError(f"setup request is in invalid state: {row.status}")
    if row.lease_expires_at and row.lease_expires_at > now:
        raise ValueError("setup request is already in progress")

    # A legacy pending row or an expired lease is recoverable.  Keep the
    # same request hash and replace only the claim owner/expiry.
    row.status = "running"
    row.claim_token = claim_token
    row.lease_expires_at = now + _SETUP_CLAIM_LEASE
    await db.commit()
    return row, None


async def configure_apac_setup(*, support_db, catalog_db, order_db,
                               tenant_id: str, config: dict,
                               dry_run: bool = False) -> dict:
    """Apply one declarative, repeat-safe E1-E4 setup request."""
    tenant_id = _require_tenant_id(tenant_id)
    errors = validate_apac_setup(config)
    if not isinstance(config, dict):
        return {"ok": False, "mode": "preview", "counts": {},
                "errors": errors, "warnings": []}
    warnings: list[str] = []
    if not errors:
        for row in config.get("payment_methods", []):
            status = _payment_method_static_status(
                str(row.get("code") or "").strip().lower(),
                cod=bool(row.get("cod", False)),
                config=row.get("config") or {})
            if row.get("enabled", True) and status:
                warnings.append(
                    f"payment_methods.{row.get('code')}: {status}; not advertised")
            elif row.get("enabled", True):
                warnings.append(
                    f"payment_methods.{row.get('code')}: "
                    "Order route is checked after apply for each destination/currency")
        for row in config.get("tax_rules", []):
            warnings.append(
                f"tax_rules.{str(row.get('country') or '').upper()}: "
                "operator_configured_unverified_rate; no tax authority connector")
        for row in config.get("carrier_routes", []):
            available, status = _carrier_integration_status(
                str(row.get("carrier_code") or "").strip().lower())
            if row.get("active", True) and not available:
                warnings.append(
                    f"carrier_routes.{row.get('carrier_code')}: {status}; "
                    "not advertised for automatic routing")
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
                "errors": errors, "warnings": warnings}

    request_id = str(config.get("request_id") or "").strip()
    setup_receipt = None
    if request_id:
        setup_receipt, replay = await _claim_setup_request(
            support_db, tenant_id=tenant_id, request_id=request_id,
            request_hash=_setup_request_hash(config))
        if replay is not None:
            return replay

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
            order_db, tenant_id=tenant_id,
            country=str(row["country"]).strip().upper(),
            regime=str(row["regime"]).strip().lower(), rate_bps=row["rate_bps"],
            de_minimis_cents=row.get("de_minimis_cents", 0),
            registration_threshold_cents=row.get("registration_threshold_cents", 0),
            reverse_charge=row.get("reverse_charge", False),
            invoice_required=row.get("invoice_required", False),
            active=row.get("active", True), notes=row.get("notes", ""),
            effective_from=_dt(row.get("effective_from")),
            effective_to=_dt(row.get("effective_to")))
    await order_db.commit()
    result = {"ok": True, "mode": "apply", "counts": counts, "errors": [],
              "warnings": warnings}
    if setup_receipt is not None:
        completed = await support_db.scalar(select(ApacSetupRequest).where(
            ApacSetupRequest.id == setup_receipt.id,
            ApacSetupRequest.status == "running",
            ApacSetupRequest.claim_token == setup_receipt.claim_token))
        if completed is None:
            raise ValueError("setup request claim was lost; retry after lease")
        completed.status = "applied"
        completed.result = result
        completed.lease_expires_at = None
        await support_db.commit()
    return result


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


def _reject_sensitive_config(value: Any, *, path: str = "config") -> None:
    """Prevent plaintext provider credentials entering JSON columns."""
    if isinstance(value, dict):
        for key, child in value.items():
            if str(key).strip().lower() in _SENSITIVE_CONFIG_KEYS:
                raise ValueError(
                    f"{path}.{key} is not allowed; use secret or secret_ref")
            _reject_sensitive_config(child, path=f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _reject_sensitive_config(child, path=f"{path}[{index}]")


# ============================ E1 · 通知 ============================
async def register_provider(db, *, tenant_id: str, code: str,
                            channel: str, display_name: str = "",
                            enabled: bool = True, config: dict | None = None,
                            secret: str = "",
                            secret_ciphertext: str = "",
                            secret_masked: str = "") -> NotificationProvider:
    if channel not in NOTIFICATION_CHANNELS:
        raise ValueError(f"unknown notification channel: {channel}")
    _reject_sensitive_config(config or {}, path="provider.config")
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
    _reject_sensitive_config(payload or {}, path="notification.payload")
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


@dataclass(frozen=True)
class DeliveryResult:
    """Normalised result returned by every notification transport.

    ``status`` is intentionally a small vocabulary.  Adapters must not make
    the outbox guess whether a provider response is safe to retry; that
    decision belongs at the provider boundary where HTTP/SMTP semantics are
    known.  ``provider_message_id`` is an external receipt, when a provider
    exposes one (LINE push, for example, may legitimately return none).
    """

    status: str
    error: str = ""
    provider_message_id: str = ""
    retry_after_seconds: int | None = None

    def __post_init__(self) -> None:
        if self.status not in {"success", "retryable", "permanent"}:
            raise ValueError(f"invalid notification delivery status: {self.status}")

    @classmethod
    def success(cls, provider_message_id: str = "") -> "DeliveryResult":
        return cls("success", provider_message_id=provider_message_id)

    @classmethod
    def retryable(cls, error: str, *, retry_after_seconds: int | None = None
                  ) -> "DeliveryResult":
        return cls("retryable", error=_safe_delivery_error(error),
                   retry_after_seconds=retry_after_seconds)

    @classmethod
    def permanent(cls, error: str) -> "DeliveryResult":
        return cls("permanent", error=_safe_delivery_error(error))


# Friendly alias for callers that use the word "outcome" for this contract.
DeliveryOutcome = DeliveryResult


class NotificationAdapter(Protocol):
    async def deliver(self, message: NotificationMessage,
                      provider: NotificationProvider) -> DeliveryResult:
        """Send one outbox row and return a classified result."""


# The registry is deliberately process-local and dependency-injectable.  A
# tenant/provider selects a registered adapter by provider code first, then by
# channel.  Tests and deployments may register a provider-specific adapter;
# unknown entries fail closed in ``_deliver`` instead of silently succeeding.
NOTIFICATION_ADAPTERS: dict[str, Any] = {}
_NOTIFICATION_ADAPTERS = NOTIFICATION_ADAPTERS
PROVIDER_ADAPTERS = NOTIFICATION_ADAPTERS


def register_notification_adapter(name: str, adapter: Any) -> Any:
    """Register (or replace) an adapter under a provider code or channel.

    Adapters are injected as objects implementing ``deliver``.  A callable is
    accepted as a small testing/integration convenience and is invoked with
    ``(message, provider)``.  Registration never stores credentials.
    """
    key = str(name or "").strip().lower()
    if not key:
        raise ValueError("notification adapter name is required")
    if (not callable(adapter)
            and not callable(getattr(adapter, "deliver", None))
            and not callable(getattr(adapter, "send", None))):
        raise TypeError("notification adapter must be callable or implement deliver")
    NOTIFICATION_ADAPTERS[key] = adapter
    return adapter


def unregister_notification_adapter(name: str) -> None:
    NOTIFICATION_ADAPTERS.pop(str(name or "").strip().lower(), None)


# Compatibility spelling for integrations that call this a provider registry.
register_provider_adapter = register_notification_adapter


def _safe_delivery_error(error: Any) -> str:
    """Keep provider errors useful without copying response bodies/secrets."""
    text = str(error or "delivery failed").replace("\n", " ").replace("\r", " ")
    text = re.sub(r"(?i)(bearer\s+)[^\s,;]+", r"\1[redacted]", text)
    text = re.sub(
        r"(?i)((?:access[_-]?token|api[_-]?key|password|secret)=)[^\s,;&]+",
        r"\1[redacted]", text)
    # Adapters pass stable reason/status strings.  Limit unexpected exceptions
    # to a short, non-sensitive diagnostic before it reaches the message row.
    return text[:240]


def _provider_secret(provider: NotificationProvider, channel: str) -> str:
    """Resolve a channel token from SecretBox or an explicitly named setting.

    Raw token values in ``NotificationProvider.config`` are not accepted.  A
    provider may hold an encrypted ``secret_ciphertext`` or point at one of
    the narrowly allow-listed settings below.  Neither route writes the
    plaintext into ``NotificationMessage``.
    """
    ciphertext = str(getattr(provider, "secret_ciphertext", "") or "")
    if ciphertext:
        # Let SecretBoxError reach the adapter and become a permanent,
        # fail-closed configuration result; never fall back to config JSON.
        return require_secret_box().decrypt(ciphertext).strip()

    config = getattr(provider, "config", None) or {}
    reference = str(config.get("secret_ref") or
                    config.get("access_token_ref") or "").strip()
    settings_by_channel = {
        "line": ("LINE_CHANNEL_ACCESS_TOKEN", "LINE_ACCESS_TOKEN"),
        "whatsapp": ("WHATSAPP_ACCESS_TOKEN", "WHATSAPP_CLOUD_ACCESS_TOKEN"),
    }
    allowed = settings_by_channel.get(channel, ())
    if reference:
        if reference not in allowed:
            raise ValueError("unsupported notification secret reference")
        return str(getattr(settings, reference, "") or "").strip()
    for attr in allowed:
        value = str(getattr(settings, attr, "") or "").strip()
        if value:
            return value
    return ""


def _safe_https_url(value: str, *, allowed_hosts: set[str] | None = None) -> str:
    """Validate an adapter endpoint and make redirects opt-out by design."""
    raw = str(value or "").strip()
    parsed = urlsplit(raw)
    host = (parsed.hostname or "").lower().rstrip(".")
    if (parsed.scheme.lower() != "https" or not host or parsed.username
            or parsed.password or parsed.fragment or parsed.query):
        raise ValueError("notification endpoint must be an absolute HTTPS URL")
    if allowed_hosts and host not in allowed_hosts:
        raise ValueError("notification endpoint host is not allowed")
    if (host in {"localhost", "localhost.localdomain"} or
            host.endswith(".localhost") or host.endswith(".local")):
        raise ValueError("notification endpoint cannot target a local host")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        address = None
    if address is not None and (address.is_private or address.is_loopback
                                or address.is_link_local or address.is_reserved
                                or address.is_unspecified):
        raise ValueError("notification endpoint cannot target a private address")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("notification endpoint has an invalid port") from exc
    if port not in (None, 443):
        raise ValueError("notification endpoint must use HTTPS port 443")
    return raw


def _retry_after(value: str | None) -> int | None:
    """Parse RFC 7231 Retry-After as bounded seconds, without logging it."""
    raw = str(value or "").strip()
    if not raw:
        return None
    try:
        return max(0, min(7 * 24 * 3600, int(raw)))
    except ValueError:
        try:
            target = parsedate_to_datetime(raw)
            if target.tzinfo is None:
                target = target.replace(tzinfo=datetime.now().astimezone().tzinfo)
            seconds = int((target - datetime.now(target.tzinfo)).total_seconds())
            return max(0, min(7 * 24 * 3600, seconds))
        except (TypeError, ValueError, OverflowError):
            return None


def _response_message_id(response: httpx.Response) -> str:
    """Extract only documented receipt fields; never persist arbitrary body."""
    try:
        data = response.json()
    except (ValueError, TypeError):
        return ""
    candidates: list[Any] = []
    if isinstance(data, dict):
        for key in ("message_id", "messageId", "id", "request_id", "requestId"):
            candidates.append(data.get(key))
        for key in ("messages", "message", "contacts"):
            values = data.get(key)
            if isinstance(values, list) and values:
                item = values[0]
                if isinstance(item, dict):
                    candidates.extend(item.get(k) for k in
                                      ("id", "message_id", "messageId", "wa_id"))
    for value in candidates:
        if (isinstance(value, str) and value.strip()
                and "://" not in value and "?" not in value):
            return value.strip()[:255]
    return ""


class _HttpNotificationAdapter:
    """Common secure HTTP handling for LINE and WhatsApp adapters."""

    timeout = httpx.Timeout(15.0, connect=3.0, read=12.0, write=5.0, pool=3.0)

    async def _post(self, url: str, *, headers: dict[str, str], payload: dict,
                    permanent_prefix: str = "provider",
                    allowed_hosts: set[str] | None = None) -> DeliveryResult:
        try:
            url = _safe_https_url(url, allowed_hosts=allowed_hosts)
        except ValueError as exc:
            return DeliveryResult.permanent(str(exc))
        try:
            # ``trust_env=False`` avoids ambient proxy credentials and
            # ``follow_redirects=False`` prevents a provider redirect from
            # forwarding the bearer token to another host.
            async with httpx.AsyncClient(timeout=self.timeout,
                                         follow_redirects=False,
                                         trust_env=False) as client:
                response = await client.post(url, json=payload, headers=headers)
        except (httpx.TimeoutException, TimeoutError):
            return DeliveryResult.retryable(f"{permanent_prefix} timeout")
        except httpx.HTTPError:
            return DeliveryResult.retryable(f"{permanent_prefix} transport error")
        except OSError:
            return DeliveryResult.retryable(f"{permanent_prefix} transport error")

        status = int(response.status_code)
        if 200 <= status < 300:
            return DeliveryResult.success(_response_message_id(response))
        if status == 429:
            return DeliveryResult.retryable(
                f"{permanent_prefix} rate limited (http_status=429)",
                retry_after_seconds=_retry_after(response.headers.get("Retry-After")))
        if status in {408, 425} or 500 <= status <= 599:
            return DeliveryResult.retryable(
                f"{permanent_prefix} temporary failure (http_status={status})",
                retry_after_seconds=_retry_after(response.headers.get("Retry-After")))
        if 300 <= status < 400:
            return DeliveryResult.permanent(
                f"{permanent_prefix} redirect rejected (http_status={status})")
        if 400 <= status < 500:
            return DeliveryResult.permanent(
                f"{permanent_prefix} rejected (http_status={status})")
        return DeliveryResult.permanent(
            f"{permanent_prefix} unexpected response (http_status={status})")


class EmailNotificationAdapter:
    """Transactional email adapter backed by the existing SMTP mailer."""

    @staticmethod
    def _smtp_ready() -> tuple[bool, str]:
        # ``send_email`` intentionally keeps a dev log fallback for OTP
        # development.  Notification delivery cannot use that fallback: an
        # outbox row is sent only after a real SMTP attempt is possible.
        if not str(getattr(settings, "SMTP_HOST", "") or "").strip():
            return False, "SMTP configuration invalid (missing_host)"
        try:
            port = int(getattr(settings, "SMTP_PORT", 465))
        except (TypeError, ValueError):
            return False, "SMTP configuration invalid (invalid_port)"
        if not 1 <= port <= 65535:
            return False, "SMTP configuration invalid (invalid_port)"
        if not str(getattr(settings, "SMTP_FROM", "") or
                   getattr(settings, "SMTP_USER", "") or "").strip():
            return False, "SMTP configuration invalid (missing_sender)"
        user = bool(str(getattr(settings, "SMTP_USER", "") or "").strip())
        password = bool(str(getattr(settings, "SMTP_PASSWORD", "") or "").strip())
        if user != password:
            return False, "SMTP configuration invalid (incomplete_auth)"
        return True, ""

    async def deliver(self, message: NotificationMessage,
                      provider: NotificationProvider) -> DeliveryResult:
        ready, error = self._smtp_ready()
        if not ready:
            return DeliveryResult.retryable(error)
        try:
            provider_id = await send_email(message.recipient, message.subject,
                                           message.body)
            return DeliveryResult.success(
                str(provider_id or "") if provider_id else "")
        except MailNotConfigured as exc:
            return DeliveryResult.retryable(str(exc))
        except (ValueError, TypeError):
            return DeliveryResult.permanent("SMTP rejected message")
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPAuthenticationError,
                smtplib.SMTPDataError) as exc:
            # SMTP 4xx responses (451/454/etc.) are transient; 5xx responses
            # and invalid recipients/auth are permanent for this outbox row.
            code = getattr(exc, "smtp_code", None)
            if code is None and isinstance(exc, smtplib.SMTPRecipientsRefused):
                recipients = getattr(exc, "recipients", {}) or {}
                codes = [item[0] for item in recipients.values()
                         if isinstance(item, tuple) and item]
                code = max(codes) if codes else None
            if isinstance(code, bytes):
                try:
                    code = int(code)
                except ValueError:
                    code = None
            if isinstance(code, int) and 400 <= code < 500:
                return DeliveryResult.retryable(
                    f"SMTP temporary rejection (smtp_status={code})")
            return DeliveryResult.permanent(
                f"SMTP rejected message ({exc.__class__.__name__})")
        except (smtplib.SMTPException, OSError, TimeoutError):
            return DeliveryResult.retryable("SMTP transport failure")
        except Exception:  # noqa: BLE001 - transport libraries vary by impl
            return DeliveryResult.retryable("SMTP transport failure")


class LineMessagingAdapter(_HttpNotificationAdapter):
    """LINE Messaging API push adapter (Bearer token in an HTTP header)."""

    async def deliver(self, message: NotificationMessage,
                      provider: NotificationProvider) -> DeliveryResult:
        config = getattr(provider, "config", None) or {}
        try:
            token = _provider_secret(provider, "line")
        except (SecretBoxError, ValueError):
            return DeliveryResult.permanent("LINE provider secret unavailable")
        if not token:
            return DeliveryResult.permanent("LINE provider not configured")
        recipient = str(message.recipient or "").strip()
        if not recipient:
            return DeliveryResult.permanent("LINE recipient is required")
        endpoint = str(config.get("endpoint") or
                       "https://api.line.me/v2/bot/message/push").strip()
        # The default host is fixed by the provider.  Custom endpoints are
        # allowed only when explicitly configured as HTTPS; this keeps test
        # transports injectable without ever putting the token in a URL.
        payload = {"to": recipient, "messages": [{
            "type": "text", "text": str(message.body or "")[:5000]}]}
        headers = {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
            # Stable provider retry key makes an HTTP retry idempotent where
            # LINE supports it, independently of our durable outbox key.
            "X-Line-Retry-Key": str(message.idempotency_key or message.id),
        }
        return await self._post(endpoint, headers=headers, payload=payload,
                                permanent_prefix="LINE",
                                allowed_hosts={"api.line.me"})


class WhatsAppCloudAdapter(_HttpNotificationAdapter):
    """WhatsApp Cloud API text-message adapter."""

    async def deliver(self, message: NotificationMessage,
                      provider: NotificationProvider) -> DeliveryResult:
        config = getattr(provider, "config", None) or {}
        try:
            token = _provider_secret(provider, "whatsapp")
        except (SecretBoxError, ValueError):
            return DeliveryResult.permanent("WhatsApp provider secret unavailable")
        if not token:
            return DeliveryResult.permanent("WhatsApp provider not configured")
        phone_number_id = str(config.get("phone_number_id") or
                              getattr(settings, "WHATSAPP_PHONE_NUMBER_ID", "") or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]{1,128}", phone_number_id):
            return DeliveryResult.permanent("WhatsApp phone_number_id is required")
        version = str(config.get("api_version") or
                      getattr(settings, "WHATSAPP_API_VERSION", "v20.0") or "v20.0").strip()
        if not re.fullmatch(r"v[0-9]+(?:\.[0-9]+)?", version):
            return DeliveryResult.permanent("WhatsApp API version is invalid")
        endpoint = str(config.get("endpoint") or
                       f"https://graph.facebook.com/{version}/{phone_number_id}/messages").strip()
        recipient = str(message.recipient or "").strip()
        if not recipient:
            return DeliveryResult.permanent("WhatsApp recipient is required")
        payload = {
            "messaging_product": "whatsapp",
            "to": recipient,
            "type": "text",
            "text": {"preview_url": False, "body": str(message.body or "")[:4096]},
        }
        headers = {"Authorization": f"Bearer {token}",
                   "Content-Type": "application/json"}
        return await self._post(endpoint, headers=headers, payload=payload,
                                permanent_prefix="WhatsApp",
                                allowed_hosts={"graph.facebook.com"})


register_notification_adapter("email", EmailNotificationAdapter())
register_notification_adapter("line", LineMessagingAdapter())
register_notification_adapter("whatsapp", WhatsAppCloudAdapter())

# Short aliases keep the adapter names convenient for dependency injection
# without exposing a second registry or a second implementation.
EmailAdapter = EmailNotificationAdapter
LineAdapter = LineMessagingAdapter
WhatsAppAdapter = WhatsAppCloudAdapter


def _coerce_retry_after(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return max(0, min(7 * 24 * 3600, int(value)))
    except (TypeError, ValueError, OverflowError):
        return None


def _normalise_delivery_result(value: Any) -> DeliveryResult:
    """Allow small injected adapters to return tuple/dict results safely."""
    if isinstance(value, DeliveryResult):
        return value
    if isinstance(value, dict):
        status = str(value.get("status") or "").lower()
        if status in {"success", "retryable", "permanent"}:
            return DeliveryResult(
                status=status,
                error=_safe_delivery_error(value.get("error", "")),
                provider_message_id=str(value.get("provider_message_id") or
                                        value.get("message_id") or "")[:255],
                retry_after_seconds=_coerce_retry_after(
                    value.get("retry_after_seconds")))
    if isinstance(value, tuple) and len(value) >= 2:
        ok, error = value[0], value[1]
        return (DeliveryResult.success() if ok else
                DeliveryResult.retryable(str(error or "delivery failed")))
    if isinstance(value, bool):
        return DeliveryResult.success() if value else DeliveryResult.retryable(
            "provider delivery failed")
    raise TypeError("notification adapter returned an invalid result")


async def _deliver(message: NotificationMessage,
                   provider: NotificationProvider | None = None) -> DeliveryResult:
    """Deliver one row through its registered adapter; never simulate success."""
    provider = provider or getattr(message, "_notification_provider", None)
    if provider is None:
        return DeliveryResult.permanent("notification provider unavailable")
    code = str(getattr(provider, "code", "") or "").strip().lower()
    channel = str(getattr(provider, "channel", "") or
                  getattr(message, "channel", "") or "").strip().lower()
    adapter = NOTIFICATION_ADAPTERS.get(code) or NOTIFICATION_ADAPTERS.get(channel)
    if adapter is None:
        return DeliveryResult.permanent(
            f"notification channel/provider unsupported ({channel or code or 'unknown'})")
    try:
        deliver = (getattr(adapter, "deliver", None) or
                   getattr(adapter, "send", None))
        value = (await deliver(message, provider) if callable(deliver) else
                 await adapter(message, provider))
        return _normalise_delivery_result(value)
    except Exception:  # noqa: BLE001 - an adapter cannot poison the worker
        # Do not log the exception text/traceback: third-party transports can
        # include Authorization headers or provider response bodies in it.
        log.error("notification adapter failed channel=%s", channel or code)
        return DeliveryResult.retryable("notification adapter transport failure")


async def dispatch_pending(db, *, limit: int = 100) -> int:
    """发送 pending/failed 且已到重试时间的消息；返回本次处理条数。"""
    now = _NOW()
    rows = (await db.scalars(select(NotificationMessage).where(
        NotificationMessage.status.in_(["pending", "failed"]),
        NotificationMessage.attempts < NotificationMessage.max_attempts,
        or_(NotificationMessage.next_retry_at.is_(None),
            NotificationMessage.next_retry_at <= now))
        .order_by(NotificationMessage.created_at)
        .with_for_update(skip_locked=True).limit(limit))).all()
    handled = 0
    for msg in rows:
        provider = await db.scalar(select(NotificationProvider).where(
            NotificationProvider.id == msg.provider_id,
            NotificationProvider.tenant_id == msg.tenant_id))
        if provider is not None and not provider.enabled:
            provider = None
        # Keep a compatibility call shape for injected tests that replace
        # ``_deliver(message)``; the provider is attached only in memory and
        # is never serialized into the message row.
        setattr(msg, "_notification_provider", provider)
        msg.attempts += 1
        result = _normalise_delivery_result(await _deliver(msg))
        if result.status == "success":
            msg.status = "sent"
            msg.sent_at = now
            msg.last_error = ""
            msg.next_retry_at = None
            if result.provider_message_id:
                msg.provider_message_id = result.provider_message_id[:255]
        elif result.status == "permanent" or msg.attempts >= msg.max_attempts:
            msg.status = "dead"
            msg.last_error = result.error or "permanent provider failure"
            msg.next_retry_at = None
        else:
            msg.status = "failed"
            msg.last_error = result.error or "retryable provider failure"
            delay = _coerce_retry_after(result.retry_after_seconds)
            if delay is None:
                delay = min(3600, 2 ** min(msg.attempts, 10))
            msg.next_retry_at = now + timedelta(seconds=max(0, delay))
        handled += 1
    await db.flush()
    return handled


async def dispatch_due_notifications(*, limit: int = 100) -> int:
    async with db_mod.session_for(ERP) as db:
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
    await require_active_contact(
        db, tenant_id=tenant_id, contact_id=contact_id)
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
    await require_active_contact(
        db, tenant_id=tenant_id, contact_id=contact_id)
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
    await require_active_contact(
        db, tenant_id=tenant_id, contact_id=contact_id)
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
    await require_active_contact(
        db, tenant_id=tenant_id, contact_id=contact_id)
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
                                  tenant_id: str = "",
                                  now: datetime | None = None) -> CustomerSubscription:
    query = select(CustomerSubscription).where(
        CustomerSubscription.id == subscription_id)
    if tenant_id:
        query = query.where(CustomerSubscription.tenant_id == tenant_id)
    row = await db.scalar(query)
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
    await require_active_contact(
        db, tenant_id=tenant_id, contact_id=contact_id)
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
                                  config: dict | None = None) -> SimpleNamespace:
    tenant_id = _require_tenant_id(tenant_id)
    code = str(code or "").strip().lower()
    if code not in PAYMENT_METHODS:
        raise ValueError(f"unknown payment method: {code}")
    if not isinstance(config or {}, dict):
        raise ValueError("payment method config must be an object")
    _reject_sensitive_config(config or {}, path="payment_method.config")
    if str(kind or "").strip().lower() not in _PAYMENT_KINDS:
        raise ValueError(f"unsupported payment method kind: {kind}")
    countries = _normalise_country_list(countries)
    currencies = _normalise_currency_list(currencies)
    payload = {"code": code, "display_name": display_name or code,
               "kind": str(kind or "wallet").strip().lower(),
               "countries": countries, "currencies": currencies, "cod": cod,
               "enabled": enabled, "config": config or {}}
    row = SimpleNamespace(**await ErpOrderClient().upsert_payment_method(
        tenant_id, payload, db=db))
    row.available, row.availability = await _order_payment_method_status(
        tenant_id=tenant_id, code=code, countries=countries,
        currencies=currencies, cod=bool(cod), enabled=bool(enabled),
        config=config or {}, db=db)
    return row


async def list_payment_methods(db, *, tenant_id: str, country: str = "",
                               currency: str = "",
                               cod: bool | None = None,
                               usable_only: bool = True
                               ) -> list[SimpleNamespace]:
    tenant_id = _require_tenant_id(tenant_id)
    if country:
        country = _normalise_country(country)
    if currency:
        currency = _normalise_currency_list([currency])[0]
    if not country or not currency:
        # A provider route cannot be inferred safely across a multi-market
        # declaration.  Return stored rows with an explicit unavailable state
        # only when callers request the non-usable registry view.
        rows = await ErpOrderClient().list_payment_methods(
            tenant_id, country=country, currency=currency, cod=cod, db=db)
        result = []
        for raw in rows:
            row = SimpleNamespace(**raw)
            row.available = False
            row.availability = (_payment_method_static_status(
                str(getattr(row, "code", "") or "").strip().lower(),
                cod=bool(getattr(row, "cod", False)),
                config=getattr(row, "config", None) or {})
                or "route_scope_required")
            if not usable_only:
                result.append(row)
        return result
    rows = await ErpOrderClient().payment_method_availability(
        tenant_id, country=country, currency=currency, cod=cod, db=db)
    result: list[SimpleNamespace] = []
    for raw in rows:
        row = SimpleNamespace(**raw)
        if usable_only and not bool(getattr(row, "available", False)):
            continue
        result.append(row)
    return result


async def upsert_apac_tax_rule(db, *, tenant_id: str, country: str,
                               regime: str, rate_bps: int,
                               de_minimis_cents: int = 0,
                               registration_threshold_cents: int = 0,
                               reverse_charge: bool = False,
                               invoice_required: bool = False,
                               active: bool = True,
                               notes: str = "",
                               effective_from: datetime | None = None,
                               effective_to: datetime | None = None
                               ) -> SimpleNamespace:
    tenant_id = _require_tenant_id(tenant_id)
    country = _normalise_country(country, apac_only=True)
    if regime not in TAX_REGIMES:
        raise ValueError(f"unknown tax regime: {regime}")
    if _COUNTRY_REGIME.get(country) != regime:
        raise ValueError(f"tax regime does not match country: {country}")
    if isinstance(rate_bps, bool) or not isinstance(rate_bps, int):
        raise ValueError("rate_bps must be an integer")
    if not 0 <= rate_bps <= _MAX_TAX_RATE_BPS:
        raise ValueError("rate_bps must be between 0 and 10000")
    for name, value in (("de_minimis_cents", de_minimis_cents),
                        ("registration_threshold_cents",
                         registration_threshold_cents)):
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{name} must be a non-negative integer")
    if effective_from is not None and not isinstance(effective_from, datetime):
        raise ValueError("effective_from must be a datetime")
    if effective_to is not None and not isinstance(effective_to, datetime):
        raise ValueError("effective_to must be a datetime")
    if effective_from and effective_to and effective_to <= effective_from:
        raise ValueError("effective_to must be after effective_from")
    notes = str(notes or "").strip()
    if len(notes) > 255:
        raise ValueError("notes must be at most 255 characters")
    payload = {"country": country, "regime": regime, "rate_bps": rate_bps,
               "de_minimis_cents": de_minimis_cents,
               "registration_threshold_cents": registration_threshold_cents,
               "reverse_charge": reverse_charge,
               "invoice_required": invoice_required, "active": active,
               "notes": notes,
               "effective_from": (effective_from.isoformat()
                                  if effective_from else ""),
               "effective_to": (effective_to.isoformat()
                                if effective_to else "")}
    row = SimpleNamespace(**await ErpOrderClient().upsert_tax_rule(
        tenant_id, payload, db=db))
    # No tax authority connector exists at this boundary.  This is deliberately
    # exposed as operator configuration, not represented as a verified rate.
    row.authoritative = False
    row.source = "operator_configured"
    return row


def _regime_for_country(country: str) -> str:
    regime = _COUNTRY_REGIME.get(country.upper(), "")
    if not regime:
        raise ValueError(f"unsupported APAC tax country: {country}")
    return regime


async def effective_tax_rate(db, *, tenant_id: str, country: str,
                             amount_cents: int = 0,
                             at: datetime | None = None) -> int:
    tenant_id = _require_tenant_id(tenant_id)
    country = _normalise_country(country, apac_only=True)
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
        raise ValueError("amount_cents must be an integer")
    if amount_cents < 0:
        raise ValueError("amount_cents must be non-negative")
    regime = _regime_for_country(country)
    at = at or _NOW()
    rows = await ErpOrderClient().list_tax_rules(
        tenant_id, country=country, regime=regime, db=db)
    rows = [SimpleNamespace(**row) for row in rows
            if (row.get("active", True) if isinstance(row, dict)
                else bool(getattr(row, "active", True)))
            and _tax_rule_is_effective(row, at)]
    rows.sort(key=lambda row: _dt(getattr(row, "effective_from", None))
              or datetime.min, reverse=True)
    rule = rows[0] if rows else None
    if rule is None:
        return 0
    if rule.de_minimis_cents and amount_cents < rule.de_minimis_cents:
        return 0
    return rule.rate_bps


def _tax_rule_is_effective(row: Any, at: datetime) -> bool:
    """Apply optional effective windows returned by the Order authority."""
    effective_from = _dt(getattr(row, "effective_from", None))
    effective_to = _dt(getattr(row, "effective_to", None))
    if effective_from and at < effective_from:
        return False
    if effective_to and at >= effective_to:
        return False
    return True


async def tax_due_cents(db, *, tenant_id: str, country: str,
                        amount_cents: int, at: datetime | None = None,
                        incoterm: str = _DDU) -> int:
    tenant_id = _require_tenant_id(tenant_id)
    country = _normalise_country(country, apac_only=True)
    if isinstance(amount_cents, bool) or not isinstance(amount_cents, int):
        raise ValueError("amount_cents must be an integer")
    if amount_cents < 0:
        raise ValueError("amount_cents must be non-negative")
    incoterm = str(incoterm or _DDU).strip().upper()
    if incoterm not in {_DDP, _DDU, _DAP}:
        raise ValueError("incoterm must be DDP, DDU, or DAP")
    if incoterm in {_DDU, _DAP}:
        # DDU/DAP means the platform does not collect this amount at checkout;
        # carrier/import authorities may assess it on delivery.  Returning zero
        # here prevents this helper from creating a false payable amount.
        return 0
    # E4 has no tax-authority connector.  A manually configured rate is
    # explicitly unverified and cannot authorize DDP collection; returning a
    # computed amount here would turn an operator claim into a payable fact.
    raise ValueError(
        "DDP tax collection requires an authoritative tax quote; "
        "E4 only supports uncollected DDU/DAP tax declarations")


async def upsert_carrier_route(db, *, tenant_id: str, country: str,
                               carrier_code: str,
                               service_level: str = "standard",
                               priority: int = 100, cod_supported: bool = False,
                               active: bool = True,
                               config: dict | None = None) -> ApacCarrierRoute:
    tenant_id = _require_tenant_id(tenant_id)
    country = _normalise_country(country, apac_only=True)
    carrier_code = str(carrier_code or "").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9:_-]{0,31}", carrier_code):
        raise ValueError("carrier_code must be a safe provider identifier")
    service_level = str(service_level or "standard").strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", service_level):
        raise ValueError("service_level must be a safe identifier")
    if isinstance(priority, bool) or not isinstance(priority, int):
        raise ValueError("priority must be an integer")
    if not 0 <= priority <= 1_000_000:
        raise ValueError("priority must be between 0 and 1000000")
    if not isinstance(config or {}, dict):
        raise ValueError("carrier route config must be an object")
    _reject_sensitive_config(config or {}, path="carrier_route.config")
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
    # ``active`` is intentionally not rewritten for unknown providers so an
    # operator can retain a manual route declaration.  Automatic callers use
    # ``available_only=True`` and therefore never advertise this as integrated.
    await db.flush()
    return row


async def route_carrier(db, *, tenant_id: str, country: str,
                        cod: bool = False,
                        available_only: bool = True
                        ) -> list[ApacCarrierRoute]:
    tenant_id = _require_tenant_id(tenant_id)
    country = _normalise_country(country, apac_only=True)
    stmt = select(ApacCarrierRoute).where(
        ApacCarrierRoute.tenant_id == tenant_id,
        ApacCarrierRoute.country == country,
        ApacCarrierRoute.active.is_(True)).order_by(
            ApacCarrierRoute.priority, ApacCarrierRoute.carrier_code)
    rows = (await db.scalars(stmt)).all()
    if cod:
        rows = [r for r in rows if r.cod_supported]
    if available_only:
        rows = [r for r in rows
                if _carrier_integration_status(r.carrier_code)[0]]
    return rows
