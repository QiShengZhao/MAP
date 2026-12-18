"""ORDER-owned CommerceSignal contract.

The existing ``analytics_events`` table is the durable analytics authority.
This module only validates and shapes the buyer signal envelope before the
ORDER service writes it; it does not create another bus, metric, or cache.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

COMMERCE_SIGNAL_SCHEMA_VERSION = 1
COMMERCE_SIGNAL_EVENTS = frozenset({
    "page_view", "search", "search_click", "product_view", "compare",
    "add_to_cart", "begin_checkout", "payment_redirect", "payment_fail",
    "return_reason",
})
CONSENT_VALUES = frozenset({"unknown", "granted", "not_required", "denied"})
SENSITIVE_KEYS = frozenset({
    "email", "phone", "address", "line1", "line2", "zip", "postal_code",
    "name", "password", "token", "secret", "authorization", "ip", "user_agent",
})
# These are identifiers and bounded intent attributes, not financial or
# identity facts.  Owner fields (price, inventory, margin, fulfilment) never
# enter this signal contract.
SAFE_PAYLOAD_KEYS = frozenset({
    "query", "results_count", "product_id", "product_ids",
    "compare_product_ids", "order_id", "reason_code", "category_id",
    "variant_id", "placement", "checkout_items", "content_source_id",
})
SAFE_CONTEXT_KEYS = frozenset({"page", "device", "country", "placement", "experiment"})
SINGLE_VALUE_LIMITS = {
    "product_id": 36, "order_id": 36, "category_id": 64,
    "variant_id": 64, "placement": 64, "content_source_id": 128,
}
RETURN_REASON_CODES = frozenset({
    "damaged", "wrong_item", "not_as_described", "changed_mind", "late", "other",
})


class CommerceSignalError(ValueError):
    """Signal rejected before it can enter the durable authority."""


def analytics_environment(value: str | None = None) -> str:
    """Map the deployment's production name to the existing eight-character event field."""
    if value is None:
        from MAPstore.core.config import settings
        value = getattr(settings, "ENV", "prod")
    return "prod" if value == "production" else value or "prod"


@dataclass(frozen=True)
class CommerceSignal:
    tenant_id: str
    env: str
    event: str
    actor_scope: str
    actor: str
    session_id: str
    locale: str
    context: dict[str, Any]
    payload: dict[str, Any]
    occurred_at: datetime
    consent: str
    source: str
    source_version: str
    schema_version: int
    event_version: int
    idempotency_key: str

    @property
    def fingerprint(self) -> str:
        value = {
            "tenant_id": self.tenant_id, "env": self.env, "event": self.event,
            "actor_scope": self.actor_scope, "actor": self.actor,
            "session_id": self.session_id, "locale": self.locale,
            "context": self.context, "payload": self.payload,
            # Server receive time is intentionally excluded: a retried request
            # with the same idempotency key naturally receives a new timestamp.
            "consent": self.consent,
            "source": self.source, "source_version": self.source_version,
            "schema_version": self.schema_version, "event_version": self.event_version,
        }
        return hashlib.sha256(json.dumps(value, sort_keys=True,
                                         ensure_ascii=False).encode()).hexdigest()


def _bounded(value: Any, limit: int, field: str) -> str:
    result = str(value or "").strip()
    if len(result) > limit:
        raise CommerceSignalError(f"{field} exceeds maximum length")
    return result


def _bounded_scalar(value: Any, limit: int, field: str) -> str:
    """Normalize only scalar text/integer values; never stringify objects."""
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise CommerceSignalError(f"{field} must be a scalar string or integer")
    result = str(value).strip()
    if len(result) > limit:
        raise CommerceSignalError(f"{field} exceeds maximum length")
    return result


def _payload(meta: Any, event: str) -> dict[str, Any]:
    if not isinstance(meta, dict):
        return {}
    if len(meta) > 20:
        raise CommerceSignalError("payload too large")
    result: dict[str, Any] = {}
    for key, value in meta.items():
        key = str(key)
        if key.lower() in SENSITIVE_KEYS:
            raise CommerceSignalError(f"sensitive field rejected: {key}")
        if key not in SAFE_PAYLOAD_KEYS:
            raise CommerceSignalError(f"payload field not in allowlist: {key}")
        if key in {"product_ids", "compare_product_ids"}:
            limit = 50 if key == "product_ids" and event == "begin_checkout" else 3
            if not isinstance(value, list) or len(value) > limit:
                raise CommerceSignalError(f"{key} must contain at most {limit} ids")
            result[key] = [_bounded_scalar(item, 36, key) for item in value]
        elif key == "checkout_items":
            if event != "begin_checkout":
                raise CommerceSignalError("checkout_items only applies to begin_checkout")
            if not isinstance(value, list) or not value or len(value) > 50:
                raise CommerceSignalError("checkout_items must contain 1 to 50 items")
            items = []
            for item in value:
                if not isinstance(item, dict) or set(item) - {"product_id", "variant_id", "content_source_id"}:
                    raise CommerceSignalError("checkout_items must contain product/variant pairs")
                product_id = _bounded_scalar(item.get("product_id"), 36, "product_id")
                variant_id = _bounded_scalar(item.get("variant_id", ""), 64, "variant_id")
                if not product_id:
                    raise CommerceSignalError("checkout item product_id is required")
                source_id = _bounded_scalar(item.get("content_source_id", ""), 128, "content_source_id")
                items.append({"product_id": product_id, "variant_id": variant_id,
                              **({"content_source_id": source_id} if source_id else {})})
            result[key] = items
        elif key == "results_count":
            if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 1_000_000:
                raise CommerceSignalError("results_count must be a bounded integer")
            result[key] = value
        elif key == "reason_code":
            code = _bounded_scalar(value, 32, key)
            if event == "return_reason" and code not in RETURN_REASON_CODES:
                raise CommerceSignalError("return reason code is not allowlisted")
            result[key] = code
        elif key in SINGLE_VALUE_LIMITS:
            result[key] = _bounded_scalar(value, SINGLE_VALUE_LIMITS[key], key)
        else:
            result[key] = _bounded_scalar(value, 512, key)
    return result


def _context(value: Any, locale: str) -> dict[str, Any]:
    # This map is client-claimed context, not an authoritative decision fact;
    # only bounded presentation dimensions survive validation.
    if value is None:
        value = {}
    if not isinstance(value, dict) or len(value) > 8:
        raise CommerceSignalError("context must be a bounded object")
    result: dict[str, Any] = {}
    for key, child in value.items():
        key = str(key)
        if key.lower() in SENSITIVE_KEYS:
            raise CommerceSignalError(f"sensitive context rejected: {key}")
        if key not in SAFE_CONTEXT_KEYS:
            raise CommerceSignalError(f"context field not in allowlist: {key}")
        result[key] = _bounded(child, 128, key)
    if locale:
        result["locale"] = locale
    return result


def build_commerce_signal(*, tenant_id: str, event: str, session_id: str = "",
                          meta: Any = None, consent: str = "unknown",
                          context: Any = None,
                          locale: str = "", occurred_at: datetime | None = None,
                          actor_scope: str = "anonymous", actor: str = "",
                          env: str | None = None, source: str = "shopfront",
                          source_version: str = "shopfront:track-v1",
                          schema_version: int = COMMERCE_SIGNAL_SCHEMA_VERSION,
                          event_version: int = 1,
                          idempotency_key: str = "") -> CommerceSignal:
    tenant_id = _bounded(tenant_id, 36, "tenant_id")
    if not tenant_id:
        raise CommerceSignalError("tenant_id is required")
    if event not in COMMERCE_SIGNAL_EVENTS:
        raise CommerceSignalError(f"event is not in allowlist: {event}")
    if consent not in CONSENT_VALUES:
        raise CommerceSignalError("consent is invalid")
    if consent == "denied":
        raise CommerceSignalError("consent denied")
    if consent == "unknown" and meta:
        # Do not persist free-form buyer intent while consent is unresolved.
        # The legacy route explicitly maps omitted consent to not_required.
        raise CommerceSignalError("consent is required for signal payload")
    if schema_version != COMMERCE_SIGNAL_SCHEMA_VERSION or event_version < 1:
        raise CommerceSignalError("unsupported signal version")
    normalized_at = occurred_at or datetime.utcnow()
    if normalized_at.tzinfo is not None:
        normalized_at = normalized_at.astimezone(timezone.utc).replace(tzinfo=None)
    return CommerceSignal(
        tenant_id=tenant_id, env=_bounded(analytics_environment(env or None), 8, "env") or "prod",
        event=event, actor_scope=_bounded(actor_scope, 24, "actor_scope") or "anonymous",
        actor=_bounded(actor, 128, "actor"), session_id=_bounded(session_id, 64, "session_id"),
        locale=_bounded(locale, 16, "locale"), context=_context(context, _bounded(locale, 16, "locale")),
        payload=_payload(meta, event), occurred_at=normalized_at, consent=consent,
        source=_bounded(source, 16, "source") or "shopfront",
        source_version=_bounded(source_version, 32, "source_version") or "shopfront:track-v1",
        schema_version=schema_version, event_version=event_version,
        idempotency_key=_bounded(idempotency_key, 128, "idempotency_key"),
    )


__all__ = ["CommerceSignal", "CommerceSignalError", "COMMERCE_SIGNAL_EVENTS", "analytics_environment",
           "build_commerce_signal"]
