"""Tenant-safe marketing segmentation and real notification delivery planning."""
import hashlib
import json
import logging
from datetime import datetime, timedelta, timezone
from sqlalchemy import and_, exists, false, func, or_, select, true
from sqlalchemy.exc import IntegrityError
from MAPstore.backend.domain.marketing_models import (MarketingSegment, MarketingTemplate, MarketingTemplateRevision, MarketingCampaign, MarketingFlow,
    FlowEnrollment, MarketingDelivery, MarketingEvent, MarketingConsent,
    MarketingConsentHistory, MarketingProviderFeedbackReceipt)
from MAPstore.backend.domain.erp_models import CrmContact, CrmTask, ErpAuditEvent
from MAPstore.core.db_base import uid
from MAPstore.services.shop_erp.apac_market import enqueue_notification

log = logging.getLogger("shop_erp.marketing")

ALLOWED_TRIGGERS = {"welcome", "abandoned_checkout", "post_purchase", "winback"}
FLOW_STATES = {"draft", "active", "paused", "archived"}
CAMPAIGN_STATES = {"draft", "scheduled", "active", "paused", "completed", "archived"}
MARKETING_EVENT_TYPES = {
    "sent", "delivered", "open", "click", "conversion", "payment_success",
    "welcome", "contact_created", "newsletter_subscribed",
    "abandoned_checkout", "post_purchase", "order_paid", "winback",
    "referral_created",
}
SEGMENT_FIELDS = {
    "status", "segment", "country", "email", "name", "phone", "tags",
    "lead_source", "lifecycle_stage", "owner_id", "total_orders",
    "total_spent_cents", "last_order_at",
}
SEGMENT_FIELD_ALIASES = {
    "total_orders": "order_count",
    "total_spent_cents": "lifetime_value_cents",
}
SEGMENT_SQL_COLUMNS = {
    field: getattr(CrmContact, SEGMENT_FIELD_ALIASES.get(field, field))
    for field in SEGMENT_FIELDS
}
SEGMENT_STRING_FIELDS = {
    "status", "segment", "country", "email", "name", "phone",
    "lead_source", "lifecycle_stage", "owner_id",
}
SEGMENT_INTEGER_FIELDS = {"total_orders", "total_spent_cents"}
SEGMENT_DATETIME_FIELDS = {"last_order_at"}
SEGMENT_OPERATORS = {"eq", "neq", "contains", "in", "gt", "gte", "lt", "lte"}
TRIGGER_EVENTS = {
    "welcome": {"welcome", "contact_created", "newsletter_subscribed"},
    "abandoned_checkout": {"abandoned_checkout"},
    "post_purchase": {"post_purchase", "payment_success", "order_paid"},
    "winback": {"winback"},
}

CONTACT_BATCH_SIZE = 500
MARKETING_CHANNELS = {"email", "whatsapp", "line"}
FREQUENCY_CAP_STATUSES = (
    "planned", "queued", "pending", "processing",
    "sending", "sent", "delivered", "hard_bounce", "soft_bounce",
    "complaint", "applied",
)

# Flow branching is deliberately a small, declarative contract.  These names
# are the only event properties a split may inspect; arbitrary JSON paths,
# expressions, and executable values never reach the evaluator.
EVENT_PROPERTY_FIELDS = {
    "event_type", "event_key", "customer_id", "contact_id", "session_id",
    "order_id", "campaign_id", "product_id", "product_name", "sku",
    "currency", "revenue_cents", "quantity", "total_cents", "coupon_code",
    "checkout_id", "source", "utm_source", "utm_medium", "utm_campaign",
}
FLOW_SPLIT_MAX_BRANCHES = 10
FLOW_SPLIT_MAX_RULES = 40
FLOW_MAX_BRANCHES = 50
FLOW_MAX_SPLIT_RULES_TOTAL = 200

def _step_delay(step) -> int:
    return int((step or {}).get("delay_minutes", 0) or 0)


def _match_event_rule(properties: dict, rule: dict) -> bool:
    """Evaluate one allow-listed event-property rule, fail closed."""
    if not isinstance(properties, dict) or not isinstance(rule, dict):
        return False
    field = rule.get("field")
    if field not in EVENT_PROPERTY_FIELDS:
        return False
    actual = properties.get(field)
    if actual is None:
        return False
    expected = rule.get("value")
    op = rule.get("op", rule.get("operator", "eq"))
    try:
        if isinstance(actual, (int, float)) and not isinstance(actual, bool) and isinstance(expected, str):
            expected = float(expected) if "." in expected else int(expected)
        if op == "eq":
            return actual == expected
        if op == "neq":
            return actual != expected
        if op == "contains":
            return expected in actual if isinstance(actual, (str, list)) else False
        if op == "in":
            candidates = expected if isinstance(expected, (list, tuple, set)) else [
                item.strip() for item in str(expected).split(",") if item.strip()]
            return actual in candidates
        if op in {"gt", "gte", "lt", "lte"}:
            if isinstance(actual, (int, float)) and not isinstance(actual, bool):
                try:
                    expected = float(expected)
                except (TypeError, ValueError):
                    return False
            return {"gt": actual > expected, "gte": actual >= expected,
                    "lt": actual < expected, "lte": actual <= expected}[op]
    except (TypeError, ValueError):
        return False
    return False


def matches_event_rules(properties: dict, rules: dict) -> bool:
    """Evaluate the same all/any shape as profile rules for event data."""
    if not isinstance(rules, dict):
        return False
    all_rules = rules.get("all", rules.get("rules", []))
    any_rules = rules.get("any", [])
    if not isinstance(all_rules, list) or not isinstance(any_rules, list):
        return False
    if all_rules and not all(_match_event_rule(properties, rule)
                             for rule in all_rules):
        return False
    if any_rules and not any(_match_event_rule(properties, rule)
                             for rule in any_rules):
        return False
    return not all_rules and not any_rules or bool(all_rules or any_rules)


def select_split_branch(step: dict, contact, event) -> dict:
    """Return a deterministic, auditable first-match split decision."""
    properties = dict(getattr(event, "properties", {}) or {}) if event else {}
    if event:
        properties.update({
            "event_type": event.event_type,
            "event_key": event.event_key,
            "customer_id": event.customer_id,
            "contact_id": event.contact_id,
            "session_id": event.session_id,
            "order_id": event.order_id,
            "campaign_id": event.campaign_id,
        })
    branches = step.get("branches", []) if isinstance(step, dict) else []
    for index, branch in enumerate(branches):
        profile_rules = branch.get("profile_rules", {})
        profile_match = (not profile_rules or profile_rules in ({"all": []}, {"any": []})
                         or matches_segment(contact, profile_rules))
        if (profile_match
                and matches_event_rules(properties,
                                        branch.get("event_rules", {}))):
            return {
                "matched": "branch", "branch_index": index,
                "branch_id": str(branch.get("id")),
                "next_step": int(branch["next_step"]),
                "event_id": str(event.id) if event else "",
            }
    otherwise = step.get("otherwise", {}) if isinstance(step, dict) else {}
    return {
        "matched": "otherwise", "branch_index": None, "branch_id": "otherwise",
        "next_step": int(otherwise["next_step"]),
        "event_id": str(event.id) if event else "",
    }


def channel_eligibility(contact, consent, channel: str) -> tuple[bool, str]:
    """Return whether a contact can receive a channel send, fail-closed."""
    route_field = "email" if channel == "email" else "phone"
    if not consent or consent.status != "subscribed":
        if consent and consent.status == "suppressed":
            source = str(consent.source or "")
            return False, source if source.startswith("provider:") else "suppressed"
        return False, "consent"
    if not str(getattr(contact, route_field, "") or "").strip():
        return False, "missing_route"
    return True, ""


PROVIDER_FEEDBACK_TYPES = frozenset({
    "hard_bounce", "soft_bounce", "complaint",
})
# Feedback is accepted only after a real adapter handed the message to a
# provider. Dry-run, audience-suppressed, holdout and frequency-capped rows
# must never be turned into provider failures by an operator callback.
PROVIDER_FEEDBACK_DELIVERY_STATUSES = frozenset({
    "sending", "sent", "delivered", "hard_bounce", "soft_bounce",
    "complaint",
})
PROVIDER_FEEDBACK_SEVERITY = {
    "soft_bounce": 1,
    "hard_bounce": 2,
    "complaint": 3,
}
NO_SEND_PROVIDERS = frozenset({"", "internal_no_send"})


def _marketing_recipient(contact, channel: str) -> str:
    """Resolve the concrete provider destination without inventing one."""
    return str(getattr(contact, "email" if channel == "email" else "phone", "")
               or "").strip()


async def _enqueue_marketing_send(db, *, tenant_id: str, contact,
                                  channel: str, idempotency_key: str,
                                  subject: str, body: str,
                                  payload: dict) -> tuple[str, str]:
    """Create a durable notification outbox row or fail closed."""
    messages = await enqueue_notification(
        db, tenant_id=tenant_id, contact_id=contact.id,
        recipient=_marketing_recipient(contact, channel), subject=subject,
        body=body, idempotency_key=f"marketing:{idempotency_key}",
        payload=payload, channel=channel)
    message = next((row for row in messages if row.channel == channel), None)
    if message is None:
        return "provider_unavailable", ""
    return "queued", str(message.provider_id or "")


def _provider_feedback_snapshot(data: dict) -> dict:
    """Return a bounded, JSON-safe provider feedback snapshot."""
    occurred_at = data.get("occurred_at")
    if isinstance(occurred_at, datetime):
        occurred_at = occurred_at.isoformat()
    details = data.get("details") or {}
    return {
        "feedback_type": str(data.get("feedback_type") or ""),
        "provider": str(data.get("provider") or ""),
        "provider_receipt": str(data.get("provider_receipt") or ""),
        "event_key": str(data.get("event_key") or ""),
        "occurred_at": occurred_at or datetime.utcnow().isoformat(),
        "details": details if isinstance(details, dict) else {},
    }


def _feedback_occurred_at(value) -> datetime:
    """Normalize callback timestamps once for event and receipt rows."""
    if isinstance(value, datetime):
        if value.tzinfo is not None and value.utcoffset() is not None:
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return _feedback_occurred_at(parsed)
        except ValueError:
            pass
    return datetime.utcnow()


def _provider_feedback_receipt_matches(receipt, *, provider: str,
                                        provider_receipt: str,
                                        event_key: str, delivery_id: str,
                                        contact_id: str, channel: str,
                                        feedback_type: str,
                                        occurred_at: datetime,
                                        occurred_at_supplied: bool,
                                        details: dict) -> bool:
    """Compare every callback field that can affect a delivery or audit."""
    if not receipt:
        return False
    matches = (
        receipt.provider == provider
        and receipt.provider_receipt == provider_receipt
        and receipt.event_key == event_key
        and receipt.delivery_id == delivery_id
        and receipt.contact_id == contact_id
        and receipt.channel == channel
        and receipt.feedback_type == feedback_type
        and dict(receipt.details or {}) == details
    )
    return matches and receipt.occurred_at_supplied == occurred_at_supplied and (
        not occurred_at_supplied or receipt.occurred_at == occurred_at)


async def _receipt_replay_or_conflict(db, *, tenant_id: str, provider: str,
                                      provider_receipt: str, event_key: str,
                                      delivery_id: str, contact_id: str,
                                      channel: str, feedback_type: str,
                                      occurred_at: datetime,
                                      occurred_at_supplied: bool,
                                      details: dict):
    """Return an existing receipt, or raise on either unique-key conflict."""
    receipt = await db.scalar(select(MarketingProviderFeedbackReceipt).where(
        MarketingProviderFeedbackReceipt.tenant_id == tenant_id,
        MarketingProviderFeedbackReceipt.event_key == event_key))
    if receipt is None:
        receipt = await db.scalar(select(MarketingProviderFeedbackReceipt).where(
            MarketingProviderFeedbackReceipt.tenant_id == tenant_id,
            MarketingProviderFeedbackReceipt.provider == provider,
            MarketingProviderFeedbackReceipt.provider_receipt == provider_receipt))
    if receipt is None:
        return None
    if _provider_feedback_receipt_matches(
            receipt, provider=provider, provider_receipt=provider_receipt,
            event_key=event_key, delivery_id=delivery_id,
            contact_id=contact_id, channel=channel,
            feedback_type=feedback_type, occurred_at=occurred_at,
            occurred_at_supplied=occurred_at_supplied, details=details):
        return receipt
    raise ValueError("provider feedback receipt already used")


async def apply_provider_feedback(db, tenant_id: str, data: dict):
    """Apply an authenticated provider callback in the caller's transaction.

    ``MarketingProviderFeedbackReceipt`` is the database-backed idempotency
    authority. The delivery and contact rows are locked before validating a
    receipt, preserving tenant/contact/channel ownership on first delivery
    and concurrent replay. The caller commits after adding its audit row so
    hard feedback + consent + history + receipt are one transaction.
    """
    feedback_type = str(data.get("feedback_type") or "").strip().lower()
    provider = str(data.get("provider") or "").strip()
    receipt = str(data.get("provider_receipt") or "").strip()
    event_key = str(data.get("event_key") or "").strip()
    delivery_id = str(data.get("delivery_id") or "").strip()
    contact_id = str(data.get("contact_id") or "").strip()
    channel = str(data.get("channel") or "").strip().lower()
    if feedback_type not in PROVIDER_FEEDBACK_TYPES:
        raise ValueError("unsupported provider feedback type")
    if not provider or len(provider) > 32:
        raise ValueError("provider is required")
    if not receipt or len(receipt) > 255:
        raise ValueError("provider receipt is required")
    if not event_key or len(event_key) > 160:
        raise ValueError("event_key is required")
    if channel not in MARKETING_CHANNELS:
        raise ValueError("unsupported marketing channel")
    occurred_at_supplied = data.get("occurred_at") is not None
    occurred_at = _feedback_occurred_at(data.get("occurred_at"))
    details = data.get("details") or {}
    if not isinstance(details, dict):
        raise ValueError("feedback details must be an object")
    details = dict(details)
    try:
        details_size = len(json.dumps(
            details, ensure_ascii=False, separators=(",", ":"),
            allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise ValueError("feedback details must be JSON-safe") from exc
    if details_size > 16_384:
        raise ValueError("feedback details exceed 16 KiB")

    # Lock the delivery first.  It is the ownership boundary for the
    # callback, and also serializes two distinct event keys carrying one
    # provider receipt for the same send.
    delivery = await db.scalar(select(MarketingDelivery).where(
        MarketingDelivery.tenant_id == tenant_id,
        MarketingDelivery.id == delivery_id).with_for_update())
    if delivery is None:
        raise ValueError("delivery not found")
    if delivery.action != "send":
        raise ValueError("delivery is not a send")
    if delivery.contact_id != contact_id:
        raise ValueError("delivery contact mismatch")
    if delivery.channel != channel:
        raise ValueError("delivery channel mismatch")
    contact = await db.scalar(select(CrmContact).where(
        CrmContact.tenant_id == tenant_id,
        CrmContact.id == contact_id).with_for_update())
    if contact is None:
        raise ValueError("contact not found")

    existing_receipt = await _receipt_replay_or_conflict(
        db, tenant_id=tenant_id, provider=provider,
        provider_receipt=receipt, event_key=event_key,
        delivery_id=delivery.id, contact_id=contact_id, channel=channel,
        feedback_type=feedback_type, occurred_at=occurred_at,
        occurred_at_supplied=occurred_at_supplied, details=details)
    if existing_receipt is not None:
        reason = ("event_key_replay" if existing_receipt.event_key == event_key
                  else "provider_receipt_replay")
        return delivery, False, reason

    if delivery.status not in PROVIDER_FEEDBACK_DELIVERY_STATUSES:
        raise ValueError("delivery was not sent")
    if delivery.provider in NO_SEND_PROVIDERS:
        raise ValueError("delivery was not sent")
    if delivery.provider != provider:
        raise ValueError("delivery provider mismatch")

    # Keep old event keys conflict-safe during a rolling deployment. New
    # callbacks are authorized by the receipt table; this check only prevents
    # an old event row from being shadowed by a newly inserted receipt.
    old_event = await db.scalar(select(MarketingEvent).where(
        MarketingEvent.tenant_id == tenant_id,
        MarketingEvent.event_key == event_key))
    if old_event is not None:
        raise ValueError("event_key already used")

    receipt_row = MarketingProviderFeedbackReceipt(
        id=uid(), tenant_id=tenant_id, provider=provider,
        provider_receipt=receipt, event_key=event_key, delivery_id=delivery.id,
        contact_id=contact_id, channel=channel, feedback_type=feedback_type,
        occurred_at=occurred_at, occurred_at_supplied=occurred_at_supplied,
        details=details)
    db.add(receipt_row)
    try:
        # This flush is the linearization point for both unique keys. If a
        # concurrent worker won either key, rollback and read back the row;
        # never turn a mismatched payload into a successful replay.
        await db.flush()
    except IntegrityError:
        await db.rollback()
        existing_receipt = await _receipt_replay_or_conflict(
            db, tenant_id=tenant_id, provider=provider,
            provider_receipt=receipt, event_key=event_key,
            delivery_id=delivery_id, contact_id=contact_id, channel=channel,
            feedback_type=feedback_type, occurred_at=occurred_at,
            occurred_at_supplied=occurred_at_supplied, details=details)
        if existing_receipt is None:
            raise
        delivery = await db.scalar(select(MarketingDelivery).where(
            MarketingDelivery.tenant_id == tenant_id,
            MarketingDelivery.id == delivery_id))
        if (delivery is None or delivery.action != "send"
                or delivery.contact_id != contact_id
                or delivery.channel != channel):
            raise ValueError("delivery ownership conflict")
        reason = ("event_key_replay" if existing_receipt.event_key == event_key
                  else "provider_receipt_replay")
        return delivery, False, reason

    # Read the current consent before updating the delivery snapshot.  A
    # later soft bounce must never make an already-suppressed contact appear
    # eligible or erase the prior suppression reason.
    consent = await db.scalar(select(MarketingConsent).where(
        MarketingConsent.tenant_id == tenant_id,
        MarketingConsent.contact_id == contact_id,
        MarketingConsent.channel == channel).with_for_update())
    snapshot_data = dict(data)
    snapshot_data["occurred_at"] = occurred_at
    snapshot_data["details"] = details
    snapshot = _provider_feedback_snapshot(snapshot_data)
    current_feedback_type = (
        delivery.status if delivery.status in PROVIDER_FEEDBACK_TYPES else ""
    )
    should_replace_feedback = (
        PROVIDER_FEEDBACK_SEVERITY[feedback_type]
        >= PROVIDER_FEEDBACK_SEVERITY.get(current_feedback_type, 0)
    )
    effective_feedback_type = (
        feedback_type if should_replace_feedback else current_feedback_type
    )
    payload = dict(delivery.payload or {})
    if should_replace_feedback:
        payload["provider"] = provider
        payload["provider_receipt"] = receipt
        payload["provider_feedback"] = snapshot
        delivery.payload = payload
    delivery.provider = provider
    delivery.status = effective_feedback_type

    consent_snapshot = dict(delivery.consent_snapshot or {})
    if should_replace_feedback:
        consent_snapshot["provider_feedback"] = snapshot
        consent_snapshot["provider"] = provider
        consent_snapshot["provider_receipt"] = receipt
    is_global_suppression = effective_feedback_type in {
        "hard_bounce", "complaint",
    }
    consent_snapshot["suppressed"] = bool(
        is_global_suppression or (consent and consent.status == "suppressed"))
    if is_global_suppression:
        consent_snapshot["suppression_reason"] = (
            "provider_hard_bounce" if effective_feedback_type == "hard_bounce"
            else "provider_complaint")
    delivery.consent_snapshot = consent_snapshot

    # The event is the append-only feedback audit and receipt ledger.  Keep
    # provider details in properties so existing consumers remain compatible.
    event = MarketingEvent(
        id=uid(), tenant_id=tenant_id, event_type="provider_feedback",
        contact_id=contact_id, campaign_id=delivery.campaign_id or "",
        event_key=event_key, properties={
            **snapshot, "delivery_id": delivery.id, "contact_id": contact_id,
            "channel": channel,
        }, occurred_at=occurred_at, occurred_at_supplied=True)
    db.add(event)

    if is_global_suppression:
        if consent is None:
            consent = MarketingConsent(
                id=uid(), tenant_id=tenant_id, contact_id=contact_id,
                channel=channel)
            db.add(consent)
        # Provider suppression is deliberately monotonic here.  A later
        # callback can never restore subscription; only an explicit operator
        # consent workflow may do that.
        suppression_source = (
            f"provider:{provider}:{effective_feedback_type}"[:80]
        )
        if (consent.status != "suppressed"
                or consent.source != suppression_source):
            consent.status = "suppressed"
            consent.source = suppression_source
            consent.changed_at = datetime.utcnow()
            db.add(MarketingConsentHistory(
                id=uid(), tenant_id=tenant_id, contact_id=contact_id,
                channel=channel, status="suppressed", source=consent.source,
                changed_at=consent.changed_at))
    try:
        await db.flush()
    except IntegrityError as exc:
        # The receipt insert linearizes provider callbacks, but the legacy
        # MarketingEvent key remains a second database authority during the
        # rolling upgrade. If that key raced, roll back every mutation and
        # distinguish an exact receipt replay from a foreign event conflict.
        await db.rollback()
        existing_receipt = await _receipt_replay_or_conflict(
            db, tenant_id=tenant_id, provider=provider,
            provider_receipt=receipt, event_key=event_key,
            delivery_id=delivery_id, contact_id=contact_id, channel=channel,
            feedback_type=feedback_type, occurred_at=occurred_at,
            occurred_at_supplied=occurred_at_supplied, details=details)
        if existing_receipt is not None:
            replay_delivery = await db.scalar(select(MarketingDelivery).where(
                MarketingDelivery.tenant_id == tenant_id,
                MarketingDelivery.id == delivery_id))
            if (replay_delivery is None or replay_delivery.action != "send"
                    or replay_delivery.contact_id != contact_id
                    or replay_delivery.channel != channel):
                raise ValueError("delivery ownership conflict") from exc
            return replay_delivery, False, "event_key_replay"
        old_event = await db.scalar(select(MarketingEvent).where(
            MarketingEvent.tenant_id == tenant_id,
            MarketingEvent.event_key == event_key))
        if old_event is not None:
            raise ValueError("event_key already used") from exc
        raise
    return delivery, True, ""

def _value(obj, field):
    return getattr(obj, SEGMENT_FIELD_ALIASES.get(field, field), None)

def _coerce_expected(actual, expected):
    if isinstance(actual, bool):
        if isinstance(expected, str):
            return expected.strip().lower() in {"1", "true", "yes"}
    if isinstance(actual, int) and not isinstance(expected, int):
        return int(expected)
    if isinstance(actual, float) and not isinstance(expected, (int, float)):
        return float(expected)
    if isinstance(actual, datetime) and isinstance(expected, str):
        return datetime.fromisoformat(expected.replace("Z", "+00:00")).replace(
            tzinfo=None)
    return expected

def _match_one(contact, rule):
    field, op, expected = rule.get("field"), rule.get("op", "eq"), rule.get("value")
    if field not in SEGMENT_FIELDS: return False
    actual = _value(contact, field)
    if actual is None: return False
    try:
        expected = _coerce_expected(actual, expected)
        if op == "eq": return actual == expected
        if op == "neq": return actual != expected
        if op == "contains": return expected in actual if isinstance(actual, (str, list)) else False
        if op == "in":
            candidates = expected if isinstance(expected, (list, tuple, set)) else [
                item.strip() for item in str(expected).split(",") if item.strip()]
            return actual in candidates
        if op in {"gt", "gte", "lt", "lte"}:
            return {"gt": actual > expected, "gte": actual >= expected, "lt": actual < expected, "lte": actual <= expected}[op]
    except (TypeError, ValueError):
        return False
    return False

def matches_segment(contact, rules: dict) -> bool:
    """Evaluate versioned JSON rules against a CRM contact, fail closed."""
    if not isinstance(rules, dict): return False
    all_rules = rules.get("all", rules.get("rules", []))
    any_rules = rules.get("any", [])
    if all_rules and not all(_match_one(contact, r) for r in all_rules): return False
    if any_rules and not any(_match_one(contact, r) for r in any_rules): return False
    return bool(all_rules or any_rules) or rules == {}


def _segment_rule_groups(rules: dict) -> tuple[list, list]:
    """Normalize the persisted all/any contract without accepting unsafe shapes."""
    if not isinstance(rules, dict):
        raise ValueError("segment rules must be an object")
    if set(rules) - {"all", "any", "rules"}:
        raise ValueError("segment rules supports only all, any, and rules")
    if "all" in rules and "rules" in rules:
        raise ValueError("segment rules cannot contain both all and rules")
    all_rules = rules.get("all", rules.get("rules", []))
    any_rules = rules.get("any", [])
    if not isinstance(all_rules, list) or not isinstance(any_rules, list):
        raise ValueError("segment all/any rules must be arrays")
    if len(all_rules) + len(any_rules) > 100:
        raise ValueError("segment supports at most 100 rules")
    return all_rules, any_rules


def _segment_scalar(field: str, value):
    """Convert rule-builder values to the mapped CRM column's scalar type."""
    if value is None or isinstance(value, (dict, list, tuple, set)):
        raise ValueError(f"segment value for {field} must be scalar")
    if field in SEGMENT_STRING_FIELDS:
        if not isinstance(value, str):
            raise ValueError(f"segment value for {field} must be text")
        return value
    if field in SEGMENT_INTEGER_FIELDS:
        if isinstance(value, bool):
            raise ValueError(f"segment value for {field} must be an integer")
        try:
            converted = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"segment value for {field} must be an integer") from exc
        if isinstance(value, float) and value != converted:
            raise ValueError(f"segment value for {field} must be an integer")
        return converted
    if field in SEGMENT_DATETIME_FIELDS:
        if not isinstance(value, (str, datetime)):
            raise ValueError(f"segment value for {field} must be an ISO datetime")
        try:
            converted = (datetime.fromisoformat(value.replace("Z", "+00:00"))
                         if isinstance(value, str) else value)
        except ValueError as exc:
            raise ValueError(f"segment value for {field} must be an ISO datetime") from exc
        if converted.tzinfo is not None and converted.utcoffset() is not None:
            converted = converted.astimezone(timezone.utc).replace(tzinfo=None)
        return converted
    raise ValueError(f"segment field {field} is not supported")


def _segment_values(field: str, value) -> list:
    if isinstance(value, str):
        values = [item.strip() for item in value.split(",") if item.strip()]
    elif isinstance(value, (list, tuple)):
        values = list(value)
    else:
        raise ValueError(f"segment in value for {field} must be an array or CSV text")
    if not values:
        raise ValueError(f"segment in value for {field} cannot be empty")
    return [_segment_scalar(field, item) for item in values]


def _segment_tag_contains(column, value, dialect_name: str):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("segment tag value must be non-empty text")
    expected = value.strip()
    if dialect_name == "postgresql":
        tag_values = func.json_array_elements_text(column).table_valued(
            "value").alias("segment_tag")
        return exists(select(1).select_from(tag_values).where(
            tag_values.c.value == expected))
    if dialect_name in {"sqlite", "sqlite+pysqlite"}:
        tag_values = func.json_each(column).table_valued("value").alias("segment_tag")
        return exists(select(1).select_from(tag_values).where(
            tag_values.c.value == expected))
    raise ValueError("tags contains is unsupported for this database dialect")


def _segment_rule_predicate(rule: dict, dialect_name: str):
    if not isinstance(rule, dict):
        raise ValueError("each segment rule must be an object")
    if set(rule) - {"field", "op", "operator", "value"}:
        raise ValueError("segment rule contains unsupported keys")
    if ("op" in rule and "operator" in rule
            and rule["op"] != rule["operator"]):
        raise ValueError("segment rule has conflicting operators")
    field = rule.get("field")
    op = rule.get("op", rule.get("operator", "eq"))
    if field not in SEGMENT_FIELDS or field not in SEGMENT_SQL_COLUMNS:
        raise ValueError("invalid segment field")
    if op not in SEGMENT_OPERATORS:
        raise ValueError("invalid segment operator")
    column = SEGMENT_SQL_COLUMNS[field]
    if field == "tags":
        if op != "contains":
            raise ValueError("tags only supports exact contains semantics")
        return _segment_tag_contains(column, rule.get("value"), dialect_name)
    if op == "contains":
        if field not in SEGMENT_STRING_FIELDS:
            raise ValueError("contains is only supported for text fields")
        expected = _segment_scalar(field, rule.get("value"))
        if not expected:
            raise ValueError("segment contains value cannot be empty")
        return and_(column.is_not(None), column.contains(expected,
                                                         autoescape=True))
    if op == "in":
        expression = column.in_(_segment_values(field, rule.get("value")))
    else:
        expected = _segment_scalar(field, rule.get("value"))
        expression = {"eq": column == expected, "neq": column != expected,
                      "gt": column > expected, "gte": column >= expected,
                      "lt": column < expected, "lte": column <= expected}[op]
    return and_(column.is_not(None), expression)


def compile_segment_predicate(rules: dict, dialect_name: str = "sqlite"):
    """Compile validated dynamic-segment rules to a parameterized SQL predicate.

    This intentionally raises for invalid or dialect-dependent rules. Callers
    translate that to a 422/failed preflight rather than scanning the tenant.
    """
    all_rules, any_rules = _segment_rule_groups(rules)
    predicates = [_segment_rule_predicate(rule, dialect_name)
                  for rule in all_rules]
    any_predicates = [_segment_rule_predicate(rule, dialect_name)
                      for rule in any_rules]
    if predicates and any_predicates:
        return and_(*predicates, or_(*any_predicates))
    if predicates:
        return and_(*predicates)
    if any_predicates:
        return or_(*any_predicates)
    return true() if rules == {} else false()


def segment_contacts_statement(tenant_id: str, rules: dict,
                               dialect_name: str = "sqlite"):
    return select(CrmContact).where(
        CrmContact.tenant_id == tenant_id,
        CrmContact.archived_at.is_(None),
        CrmContact.merged_into_id.is_(None),
        compile_segment_predicate(rules, dialect_name))

async def validate_marketing_event(db, tenant_id: str, data: dict) -> None:
    """Validate event identity and metric-bearing properties before ingest."""
    occurred_at = data.get("occurred_at")
    if occurred_at is not None:
        if not isinstance(occurred_at, datetime):
            raise ValueError("occurred_at must be a datetime")
        if occurred_at.tzinfo is not None and occurred_at.utcoffset() is not None:
            occurred_at = occurred_at.astimezone(timezone.utc).replace(tzinfo=None)
            data["occurred_at"] = occurred_at
        now = datetime.utcnow()
        if occurred_at > now + timedelta(minutes=5):
            raise ValueError("occurred_at cannot be more than 5 minutes in the future")
        if occurred_at < now - timedelta(days=365):
            raise ValueError("occurred_at cannot be older than 365 days")
    event_type = str(data.get("event_type") or "")
    if event_type not in MARKETING_EVENT_TYPES:
        raise ValueError("unsupported marketing event type")
    properties = data.get("properties") or {}
    if not isinstance(properties, dict) or len(properties) > 50:
        raise ValueError("event properties must be an object with at most 50 keys")
    try:
        properties_size = len(json.dumps(
            properties, ensure_ascii=False, separators=(",", ":"),
            allow_nan=False).encode("utf-8"))
    except (TypeError, ValueError) as exc:
        raise ValueError("event properties must be JSON-safe") from exc
    if properties_size > 32_768:
        raise ValueError("event properties exceed 32 KiB")
    for money_key in ("revenue_cents", "value_cents"):
        money = properties.get(money_key)
        if money is not None and (isinstance(money, bool) or
                                  not isinstance(money, int) or
                                  money < 0 or money > 10**12):
            raise ValueError(
                f"{money_key} must be an integer from 0 to 1000000000000")
    variant_id = properties.get("variant_id")
    if variant_id is not None and (not isinstance(variant_id, str) or
                                   not variant_id.strip() or len(variant_id) > 64):
        raise ValueError("variant_id must be a non-empty string of at most 64 characters")
    for key, value in properties.items():
        if not isinstance(key, str) or len(key) > 64:
            raise ValueError("event property keys are invalid")
        if isinstance(value, (dict, list)) and key not in {"metadata"}:
            raise ValueError(f"event property {key} must be scalar")
        if value is not None and not isinstance(value, (str, int, float, bool,
                                                        dict, list)):
            raise ValueError(f"event property {key} has an unsupported type")
    campaign = None
    for field, model, message in (("campaign_id", MarketingCampaign,
                                   "campaign not found"),
                                  ("contact_id", CrmContact,
                                   "contact not found")):
        value = str(data.get(field) or "").strip()
        predicates = [model.id == value, model.tenant_id == tenant_id]
        if model is CrmContact:
            predicates.extend((CrmContact.archived_at.is_(None),
                               CrmContact.merged_into_id.is_(None)))
        if value and not await db.scalar(select(model.id).where(*predicates)):
            raise ValueError(message)
        if field == "campaign_id" and value:
            campaign = await db.scalar(select(MarketingCampaign).where(
                MarketingCampaign.id == value,
                MarketingCampaign.tenant_id == tenant_id))
    if variant_id and not campaign:
        raise ValueError("variant_id requires campaign_id")
    if variant_id and campaign:
        configured = campaign.variants if isinstance(campaign.variants, list) else []
        configured_ids = {str(item.get("id") or "") for item in configured
                          if isinstance(item, dict)}
        if variant_id.strip() not in configured_ids:
            raise ValueError("variant_id is not configured for campaign")

async def _segment_contact_batches(db, tenant_id: str, rules: dict,
                                   exclude_rules: list[dict] | None = None,
                                   batch_size: int = CONTACT_BATCH_SIZE):
    """Yield a segment audience in bounded, deterministic ID batches."""
    bind = db.get_bind()
    dialect_name = bind.dialect.name if bind else "sqlite"
    last_id = None
    while True:
        stmt = segment_contacts_statement(tenant_id, rules, dialect_name)
        for excluded in exclude_rules or []:
            stmt = stmt.where(~compile_segment_predicate(excluded, dialect_name))
        if last_id is not None:
            stmt = stmt.where(CrmContact.id > last_id)
        contacts = (await db.scalars(stmt.order_by(CrmContact.id.asc())
                                     .limit(batch_size))).all()
        if not contacts:
            return
        yield contacts
        last_id = contacts[-1].id


async def segment_members(db, tenant_id, segment_id):
    """Return a segment and its lazy, bounded-memory audience iterator."""
    segment = await db.scalar(select(MarketingSegment).where(
        MarketingSegment.id == segment_id,
        MarketingSegment.tenant_id == tenant_id))
    if not segment:
        return None, None
    bind = db.get_bind()
    compile_segment_predicate(
        segment.rules, bind.dialect.name if bind else "sqlite")
    return segment, _segment_contact_batches(db, tenant_id, segment.rules)


async def _campaign_audience(db, tenant_id, include_id, exclude_ids):
    """Resolve and validate the complete campaign audience definition."""
    include = await db.scalar(select(MarketingSegment).where(
        MarketingSegment.id == (include_id or ""),
        MarketingSegment.tenant_id == tenant_id))
    if include is None:
        raise ValueError("campaign segment is required")
    if include.status != "active":
        raise ValueError("campaign segment is not active")
    if not isinstance(exclude_ids, list) or len(exclude_ids) > 15:
        raise ValueError("campaign supports at most 15 excluded segments")
    normalized = [str(item).strip() for item in exclude_ids]
    if any(not item for item in normalized) or len(set(normalized)) != len(normalized):
        raise ValueError("campaign excluded segments must be unique ids")
    if include.id in normalized:
        raise ValueError("campaign include segment cannot be excluded")
    excluded = []
    dialect_name = db.get_bind().dialect.name if db.get_bind() else "sqlite"
    compile_segment_predicate(include.rules, dialect_name)
    for segment_id in normalized:
        segment = await db.scalar(select(MarketingSegment).where(
            MarketingSegment.id == segment_id,
            MarketingSegment.tenant_id == tenant_id))
        if segment is None:
            raise ValueError("campaign excluded segment not found")
        if segment.status != "active":
            raise ValueError("campaign excluded segment is not active")
        compile_segment_predicate(segment.rules, dialect_name)
        excluded.append(segment)
    return include, excluded


async def campaign_audience_members(db, tenant_id, campaign):
    include, excluded = await _campaign_audience(
        db, tenant_id, campaign.segment_id,
        getattr(campaign, "exclude_segment_ids", []) or [])
    return include, _segment_contact_batches(
        db, tenant_id, include.rules,
        [segment.rules for segment in excluded])


async def _contact_matches_segment(db, tenant_id, contact_id, segment):
    bind = db.get_bind()
    dialect_name = bind.dialect.name if bind else "sqlite"
    return bool(await db.scalar(select(CrmContact.id).where(
        CrmContact.id == contact_id,
        CrmContact.tenant_id == tenant_id,
        CrmContact.archived_at.is_(None),
        CrmContact.merged_into_id.is_(None),
        compile_segment_predicate(segment.rules, dialect_name))))


async def flow_contact_eligibility(db, tenant_id, flow, contact) -> tuple[bool, str]:
    """Evaluate flow profile and segment gates at entry and every step."""
    if not contact or contact.archived_at is not None:
        return False, "archived_contact"
    if contact.merged_into_id is not None:
        return False, "merged_contact"
    if not matches_segment(contact, flow.profile_rules or {}):
        return False, "profile_rules"
    include_id = str(flow.include_segment_id or "").strip()
    if include_id:
        include = await db.scalar(select(MarketingSegment).where(
            MarketingSegment.id == include_id,
            MarketingSegment.tenant_id == tenant_id))
        if not include or include.status != "active":
            return False, "include_segment"
        if not await _contact_matches_segment(db, tenant_id, contact.id, include):
            return False, "include_segment"
    exclude_ids = flow.exclude_segment_ids or []
    if not isinstance(exclude_ids, list):
        return False, "exclude_segment"
    for segment_id in exclude_ids:
        excluded = await db.scalar(select(MarketingSegment).where(
            MarketingSegment.id == str(segment_id),
            MarketingSegment.tenant_id == tenant_id))
        if not excluded or excluded.status != "active":
            return False, "exclude_segment"
        if await _contact_matches_segment(db, tenant_id, contact.id, excluded):
            return False, "exclude_segment"
    return True, ""

async def _template_snapshot(db, tenant_id: str, campaign):
    """Resolve the campaign's pinned template revision without crossing tenants."""
    template_id = str(getattr(campaign, "template_id", "") or "")
    if not template_id:
        return None, None
    template = await db.scalar(select(MarketingTemplate).where(
        MarketingTemplate.id == template_id,
        MarketingTemplate.tenant_id == tenant_id))
    if not template:
        return None, None
    revision_id = str(getattr(campaign, "template_revision_id", "") or "")
    revision_stmt = select(MarketingTemplateRevision).where(
        MarketingTemplateRevision.tenant_id == tenant_id,
        MarketingTemplateRevision.template_id == template.id)
    if revision_id:
        revision_stmt = revision_stmt.where(
            MarketingTemplateRevision.id == revision_id)
    else:
        revision_stmt = revision_stmt.where(
            MarketingTemplateRevision.version == int(
                template.current_revision or 1))
    return template, await db.scalar(revision_stmt)

async def campaign_preflight(db, tenant_id, campaign, now=None):
    """Batch, fail-closed readiness check shared by activation and scheduler."""
    now = now or datetime.utcnow()
    errors, warnings = [], []
    stats = {"audience": 0, "eligible": 0, "suppressed": 0,
             "missing_route": 0, "holdout": 0, "frequency_cap": 0}
    channel = str(getattr(campaign, "channel", "") or "").strip()
    if channel not in MARKETING_CHANNELS:
        errors.append("campaign channel is required and must be supported")
    segment = None
    contact_batches = None
    try:
        segment, contact_batches = await campaign_audience_members(
            db, tenant_id, campaign)
    except ValueError as exc:
        errors.append(str(exc))

    template = None
    template_revision = None
    template_id = str(getattr(campaign, "template_id", "") or "")
    if template_id:
        template, template_revision = await _template_snapshot(
            db, tenant_id, campaign)
        if template is None:
            errors.append("campaign template not found")
        else:
            if template.status != "active":
                errors.append("campaign template is not active")
            if template.channel != channel:
                errors.append("campaign template channel does not match campaign")
            if template_revision is None:
                errors.append("campaign template revision not found")
            elif template_revision.channel != template.channel:
                errors.append("campaign template revision is inconsistent")

    variants = getattr(campaign, "variants", [])
    variants = variants if isinstance(variants, list) else []
    variant_ids, total_weight = set(), 0
    for variant in variants:
        if not isinstance(variant, dict):
            errors.append("each campaign variant must be an object")
            continue
        variant_id = str(variant.get("id") or "").strip()
        variant_name = str(variant.get("name") or "").strip()
        if not variant_id or not variant_name:
            errors.append("variant id and name are required")
        if variant_id in variant_ids:
            errors.append("variant ids must be unique")
        variant_ids.add(variant_id)
        weight = variant.get("weight_bps")
        if isinstance(weight, bool) or not isinstance(weight, int) or not 0 <= weight <= 10000:
            errors.append("variant weight_bps must be an integer from 0 to 10000")
        else:
            total_weight += weight
    if variants and total_weight != 10000:
        errors.append("variant weights must total 10000")
    if not variants:
        warnings.append("no variants configured; the default control will be used")

    base_subject = str(getattr(template_revision or template, "subject", "") or "")
    base_content = str(getattr(template_revision or template, "content", "") or "")
    if not template and not variants:
        errors.append("campaign content is required (template or variants)")
    for variant in variants:
        if not isinstance(variant, dict):
            continue
        subject = variant.get("subject") if isinstance(variant.get("subject"), str) else base_subject
        content = variant.get("content") if isinstance(variant.get("content"), str) else base_content
        if not str(content or "").strip():
            errors.append(f"variant {variant.get('id') or '(unnamed)'} has no content")
        if channel == "email" and not str(subject or "").strip():
            errors.append(f"variant {variant.get('id') or '(unnamed)'} has no email subject")
    if template and not base_content.strip() and not variants:
        errors.append("campaign template content is required")
    if template and channel == "email" and not base_subject.strip() and not variants:
        errors.append("campaign template subject is required")

    holdout_bps = int(getattr(campaign, "holdout_bps", 0) or 0)
    frequency_hours = int(getattr(campaign, "frequency_cap_hours", 0) or 0)
    if holdout_bps < 0 or holdout_bps > 5000:
        errors.append("holdout_bps must be between 0 and 5000")
    if frequency_hours < 0 or frequency_hours > 8760:
        errors.append("frequency_cap_hours is out of range")
    starts_at = getattr(campaign, "starts_at", None)
    ends_at = getattr(campaign, "ends_at", None)
    if starts_at and ends_at and ends_at <= starts_at:
        errors.append("campaign ends_at must be after starts_at")
    if ends_at and ends_at <= now:
        errors.append("campaign has ended")
    if starts_at and starts_at > now:
        warnings.append("campaign is scheduled for a future start")

    cutoff = now - timedelta(hours=frequency_hours) if frequency_hours else now
    route_field = "email" if channel == "email" else "phone"
    if contact_batches is not None:
        async for contacts in contact_batches:
            stats["audience"] += len(contacts)
            contact_ids = [contact.id for contact in contacts]
            consents = (await db.scalars(select(MarketingConsent).where(
                MarketingConsent.tenant_id == tenant_id,
                MarketingConsent.channel == channel,
                MarketingConsent.contact_id.in_(contact_ids)))).all()
            consent_by_contact = {
                consent.contact_id: consent for consent in consents}
            recent_contacts = set()
            if frequency_hours:
                recent_contacts.update((await db.scalars(
                    select(MarketingDelivery.contact_id).where(
                        MarketingDelivery.tenant_id == tenant_id,
                        MarketingDelivery.channel == channel,
                        MarketingDelivery.contact_id.in_(contact_ids),
                        MarketingDelivery.created_at >= cutoff,
                        MarketingDelivery.status.in_(
                            FREQUENCY_CAP_STATUSES)))).all())
            for contact in contacts:
                has_route = bool(str(
                    getattr(contact, route_field, "") or "").strip())
                if not has_route:
                    stats["missing_route"] += 1
                consent = consent_by_contact.get(contact.id)
                eligible, _reason = channel_eligibility(
                    contact, consent, channel)
                if not eligible:
                    stats["suppressed"] += 1
                    continue
                stats["eligible"] += 1
                digest = hashlib.sha256(
                    f"campaign:{campaign.id}:{contact.id}".encode(
                        "utf-8")).digest()
                if (holdout_bps and int.from_bytes(digest[:8], "big")
                        % 10_000 < holdout_bps):
                    stats["holdout"] += 1
                elif frequency_hours and contact.id in recent_contacts:
                    stats["frequency_cap"] += 1
    if stats["audience"] == 0:
        warnings.append("campaign audience is empty")
    return {"ready": not errors, "errors": list(dict.fromkeys(errors)),
            "warnings": list(dict.fromkeys(warnings)), **stats}

async def prepare_campaign_deliveries(db, tenant_id, campaign):
    """Materialize consent-aware provider outbox deliveries idempotently."""
    segment, contact_batches = await campaign_audience_members(
        db, tenant_id, campaign)
    template = None
    template_revision = None
    if campaign.template_id:
        template, template_revision = await _template_snapshot(
            db, tenant_id, campaign)
        if template is None:
            raise ValueError("campaign template not found")
        if template.status != "active" or template.channel != campaign.channel:
            raise ValueError("campaign template is not active for this channel")
        if template_revision is None:
            raise ValueError("campaign template revision not found")
        if template_revision.channel != template.channel:
            raise ValueError("campaign template revision is inconsistent")
    made_count = 0
    frequency_hours = int(campaign.frequency_cap_hours or 0)
    cutoff = (datetime.utcnow() - timedelta(hours=frequency_hours)
              if frequency_hours else datetime.utcnow())
    variants = campaign.variants if isinstance(campaign.variants, list) else []
    route_field = "email" if campaign.channel == "email" else "phone"
    async for contacts in contact_batches:
        # Serialize delivery materialization with CRM contact merge.  If merge
        # wins the lock, the duplicate no longer satisfies these predicates;
        # if planning wins, merge waits and subsequently supersedes/redirects
        # its pending plans in the same transaction.
        batch_ids = [contact.id for contact in contacts]
        locked_contacts = (await db.scalars(select(CrmContact).where(
            CrmContact.tenant_id == tenant_id,
            CrmContact.id.in_(batch_ids),
            CrmContact.archived_at.is_(None),
            CrmContact.merged_into_id.is_(None),
        ).order_by(CrmContact.id.asc()).with_for_update())).all()
        contacts = locked_contacts
        contact_ids = [contact.id for contact in contacts]
        if not contact_ids:
            continue
        keys = [f"campaign:{campaign.id}:v{campaign.audience_version}:{contact_id}"
                for contact_id in contact_ids]
        existing_keys = set((await db.scalars(select(
            MarketingDelivery.idempotency_key).where(
                MarketingDelivery.tenant_id == tenant_id,
                MarketingDelivery.idempotency_key.in_(keys)))).all())
        consents = (await db.scalars(select(MarketingConsent).where(
            MarketingConsent.tenant_id == tenant_id,
            MarketingConsent.channel == campaign.channel,
            MarketingConsent.contact_id.in_(contact_ids)))).all()
        consent_by_contact = {
            consent.contact_id: consent for consent in consents}
        recent_contacts = set()
        if frequency_hours:
            recent_contacts.update((await db.scalars(select(
                MarketingDelivery.contact_id).where(
                    MarketingDelivery.tenant_id == tenant_id,
                    MarketingDelivery.channel == campaign.channel,
                    MarketingDelivery.contact_id.in_(contact_ids),
                    MarketingDelivery.created_at >= cutoff,
                    MarketingDelivery.status.in_(
                        FREQUENCY_CAP_STATUSES)))).all())
        batch_made = 0
        for contact in contacts:
            key = (f"campaign:{campaign.id}:v{campaign.audience_version}:"
                   f"{contact.id}")
            if key in existing_keys:
                continue
            consent = consent_by_contact.get(contact.id)
            consent_status = consent.status if consent else "unsubscribed"
            eligible, suppression_reason = channel_eligibility(
                contact, consent, campaign.channel)
            suppressed = not eligible
            # Keep each contact's numeric experiment bucket stable across
            # revisions; the delivery idempotency key remains versioned.
            assignment_key = f"campaign:{campaign.id}:{contact.id}"
            digest = hashlib.sha256(assignment_key.encode("utf-8")).digest()
            holdout_bucket = int.from_bytes(digest[:8], "big") % 10_000
            variant_bucket = int.from_bytes(digest[8:16], "big") % 10_000
            selected_variant = {}
            cursor = 0
            for variant in variants:
                if not isinstance(variant, dict):
                    continue
                cursor += int(variant.get("weight_bps", 0) or 0)
                if variant_bucket < cursor:
                    selected_variant = variant
                    break

            subject = (template_revision.subject
                       if template_revision else "")
            content = (template_revision.content
                       if template_revision else "")
            if isinstance(selected_variant.get("subject"), str):
                subject = selected_variant["subject"]
            if isinstance(selected_variant.get("content"), str):
                content = selected_variant["content"]
            # Snapshot the actual selected content into each delivery plan.
            content_snapshot = {
                "template_id": campaign.template_id or "",
                "template_name": template.name if template else "",
                "template_updated_at": (template.updated_at.isoformat()
                                         if template else ""),
                "template_revision_id": (template_revision.id
                                          if template_revision else ""),
                "template_revision_version": (template_revision.version
                                                if template_revision else 0),
                "channel": campaign.channel,
                "subject": subject,
                "content": content,
            }

            delivery_status = "suppressed" if suppressed else "queued"
            frequency_capped = False
            if (not suppressed
                    and holdout_bucket < int(campaign.holdout_bps or 0)):
                delivery_status = "holdout"
            elif not suppressed and frequency_hours > 0:
                # Only actual planned/touch states consume a frequency cap.
                frequency_capped = contact.id in recent_contacts
                if frequency_capped:
                    delivery_status = "frequency_capped"
            provider_id = ""
            if delivery_status == "queued":
                delivery_status, provider_id = await _enqueue_marketing_send(
                    db, tenant_id=tenant_id, contact=contact,
                    channel=campaign.channel, idempotency_key=key,
                    subject=subject, body=content,
                    payload={"campaign_id": campaign.id,
                             "contact_id": contact.id,
                             "variant_id": str(selected_variant.get("id") or "")})
            row = MarketingDelivery(
                id=uid(), tenant_id=tenant_id, campaign_id=campaign.id,
                contact_id=contact.id,
                channel=campaign.channel, action="send",
                status=delivery_status,
                idempotency_key=key, provider=provider_id,
                payload={"campaign_id": campaign.id,
                         "audience_version": campaign.audience_version,
                         "goal": campaign.goal,
                         "coupon_code": campaign.coupon_code,
                         "utm": campaign.utm or {},
                         "template_id": campaign.template_id or "",
                         "template_revision_id": (template_revision.id
                                                   if template_revision else ""),
                         "template_revision_version": (template_revision.version
                                                        if template_revision else 0),
                         "variant_id": str(selected_variant.get("id") or ""),
                         "variant_name": str(selected_variant.get("name") or ""),
                         "audience": {
                             "include_segment_id": campaign.segment_id,
                             "exclude_segment_ids": list(
                                 campaign.exclude_segment_ids or []),
                             "audience_version": campaign.audience_version},
                         "content_snapshot": content_snapshot},
                consent_snapshot={
                    "status": consent_status,
                    "source": consent.source if consent else "missing",
                    "suppressed": suppressed,
                    "suppression_reason": suppression_reason if suppressed else "",
                    "holdout": delivery_status == "holdout",
                    "frequency_capped": frequency_capped,
                })
            db.add(row)
            made_count += 1
            batch_made += 1
        if batch_made:
            await db.flush()
    return made_count

def _public(row):
    return {c.name: getattr(row, c.name) for c in row.__table__.columns}

def _marketing_event_replay_matches(event: MarketingEvent, data: dict) -> bool:
    """Compare all caller-controlled event facts for exact idempotency."""
    for field in ("event_type", "customer_id", "contact_id", "session_id",
                  "order_id", "campaign_id", "event_key"):
        if str(getattr(event, field, "") or "") != str(data.get(field) or ""):
            return False
    if dict(event.properties or {}) != dict(data.get("properties") or {}):
        return False
    occurred_at = data.get("occurred_at")
    if (event.occurred_at_supplied is not None
            and bool(event.occurred_at_supplied) != (occurred_at is not None)):
        return False
    if occurred_at is not None:
        if occurred_at.tzinfo is not None and occurred_at.utcoffset() is not None:
            occurred_at = occurred_at.astimezone(timezone.utc).replace(tzinfo=None)
        if event.occurred_at != occurred_at:
            return False
    return True


async def ingest_event(db, tenant_id, data):
    key = data.get("event_key")
    old = await db.scalar(select(MarketingEvent).where(
        MarketingEvent.tenant_id == tenant_id,
        MarketingEvent.event_key == key))
    if old:
        if not _marketing_event_replay_matches(old, data):
            raise ValueError("event_key already used with different payload")
        return old, False
    await validate_marketing_event(db, tenant_id, data)
    event = MarketingEvent(
        tenant_id=tenant_id, id=uid(),
        occurred_at=data.get("occurred_at") or datetime.utcnow(),
        occurred_at_supplied=data.get("occurred_at") is not None,
        **{k: data.get(k, "") for k in ("event_type", "customer_id",
            "contact_id", "session_id", "order_id", "campaign_id",
            "event_key", "properties")})
    db.add(event)
    contact_id = event.contact_id
    if contact_id:
        contact = await db.scalar(select(CrmContact).where(
            CrmContact.id == contact_id,
            CrmContact.tenant_id == tenant_id).with_for_update())
        if (contact is None or contact.archived_at is not None
                or contact.merged_into_id is not None):
            raise ValueError("contact not found")
        flows = (await db.scalars(select(MarketingFlow).where(
            MarketingFlow.tenant_id == tenant_id,
            MarketingFlow.status == "active"))).all()
        for flow in flows:
            if event.event_type not in TRIGGER_EVENTS.get(flow.trigger, set()):
                continue
            eligible, _reason = await flow_contact_eligibility(
                db, tenant_id, flow, contact)
            if not eligible:
                continue
            enrollment_key = f"{flow.id}:{event.id}"
            existing = await db.scalar(select(FlowEnrollment).where(
                FlowEnrollment.tenant_id == tenant_id,
                FlowEnrollment.idempotency_key == enrollment_key))
            if existing:
                continue
            active = await db.scalar(select(FlowEnrollment).where(
                FlowEnrollment.tenant_id == tenant_id,
                FlowEnrollment.flow_id == flow.id,
                FlowEnrollment.contact_id == contact_id,
                FlowEnrollment.status.in_(("active", "paused"))).limit(1))
            if active:
                continue
            policy = str(flow.reentry_policy or "always")
            if policy == "once":
                prior = await db.scalar(select(FlowEnrollment.id).where(
                    FlowEnrollment.tenant_id == tenant_id,
                    FlowEnrollment.flow_id == flow.id,
                    FlowEnrollment.contact_id == contact_id).limit(1))
                if prior:
                    continue
            elif policy == "after_delay":
                latest = await db.scalar(select(FlowEnrollment).where(
                    FlowEnrollment.tenant_id == tenant_id,
                    FlowEnrollment.flow_id == flow.id,
                    FlowEnrollment.contact_id == contact_id).order_by(
                        FlowEnrollment.created_at.desc()).limit(1))
                if latest and latest.created_at and latest.created_at + timedelta(
                        hours=int(flow.reentry_after_hours or 0)) > datetime.utcnow():
                    continue
            db.add(FlowEnrollment(
                id=uid(), tenant_id=tenant_id, flow_id=flow.id,
                contact_id=contact_id, status="active", current_step=0,
                max_attempts=int(flow.max_attempts or 5),
                next_run_at=(datetime.utcnow() + timedelta(
                    minutes=_step_delay(flow.steps[0])
                    if flow.steps else 0)),
                idempotency_key=enrollment_key))
    try:
        await db.commit()
    except IntegrityError:
        # The tenant/event key constraint is the final concurrency guard. If
        # two storefront callbacks race, return the winner instead of a 500.
        await db.rollback()
        old = await db.scalar(select(MarketingEvent).where(
            MarketingEvent.tenant_id == tenant_id,
            MarketingEvent.event_key == key))
        if old:
            if not _marketing_event_replay_matches(old, data):
                raise ValueError("event_key already used with different payload")
            return old, False
        raise
    return event, True

async def run_tick(db, tenant_id, now=None, limit=100):
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    # Resolve candidates without locks, then acquire contact -> enrollment in
    # stable contact order. CRM merge uses the same lock order, so a Flow task
    # cannot create a new association on the duplicate after merge has swept
    # its rows, and opposite-direction merges cannot deadlock this runner.
    candidates = (await db.execute(select(
        FlowEnrollment.id, FlowEnrollment.contact_id).where(
            FlowEnrollment.tenant_id == tenant_id,
            FlowEnrollment.status == "active",
            FlowEnrollment.next_run_at <= now).order_by(
                FlowEnrollment.contact_id.asc(),
                FlowEnrollment.next_run_at.asc(),
                FlowEnrollment.id.asc()).limit(limit))).all()
    made = []
    for enrollment_id, candidate_contact_id in candidates:
        locked_contact_id = await db.scalar(select(CrmContact.id).where(
            CrmContact.id == candidate_contact_id,
            CrmContact.tenant_id == tenant_id).with_for_update(
                skip_locked=True))
        if locked_contact_id is None:
            # A present-but-locked contact is being merged or processed by
            # another runner. Leave its enrollment due for a later tick.
            if await db.scalar(select(CrmContact.id).where(
                    CrmContact.id == candidate_contact_id,
                    CrmContact.tenant_id == tenant_id)):
                continue
        enrollment = await db.scalar(select(FlowEnrollment).where(
            FlowEnrollment.id == enrollment_id,
            FlowEnrollment.tenant_id == tenant_id,
            FlowEnrollment.contact_id == candidate_contact_id,
            FlowEnrollment.status == "active",
            FlowEnrollment.next_run_at <= now).with_for_update(
                skip_locked=True))
        if enrollment is None:
            continue
        attempt = int(enrollment.attempts or 0) + 1
        max_attempts = max(1, int(enrollment.max_attempts or 5))
        backoff_seconds = 60
        created = None
        try:
            async with db.begin_nested():
                enrollment.attempts = attempt
                enrollment.last_attempt_at = now
                flow = await db.scalar(select(MarketingFlow).where(
                    MarketingFlow.id == enrollment.flow_id,
                    MarketingFlow.tenant_id == tenant_id))
                contact = await db.scalar(select(CrmContact).where(
                    CrmContact.id == enrollment.contact_id,
                    CrmContact.tenant_id == tenant_id))
                if not flow:
                    enrollment.status = "failed"
                    enrollment.failed_at = now
                    enrollment.last_error = "flow not found"
                    continue
                backoff_seconds = max(1, int(flow.retry_backoff_seconds or 60))
                if not contact:
                    enrollment.status = "failed"
                    enrollment.failed_at = now
                    enrollment.last_error = "contact not found"
                    continue
                if flow.status != "active":
                    enrollment.status = "paused"
                    enrollment.attempts = 0
                    continue
                if enrollment.current_step >= len(flow.steps):
                    enrollment.status = "completed"
                    enrollment.attempts = 0
                    continue
                step_index = int(enrollment.current_step)
                step = flow.steps[step_index] if isinstance(flow.steps, list) else {}
                if not isinstance(step, dict):
                    raise ValueError("invalid persisted flow step")
                action = step.get("action", "task")
                if action not in {"send", "task", "tag", "coupon", "split", "exit"}:
                    raise ValueError("invalid persisted flow action")
                key = f"{enrollment.id}:{step_index}"
                next_step = step_index + 1
                source_event = None
                if action == "split":
                    source_event_id = str(enrollment.idempotency_key or "").rsplit(":", 1)[-1]
                    if source_event_id:
                        source_event = await db.scalar(select(MarketingEvent).where(
                            MarketingEvent.id == source_event_id,
                            MarketingEvent.tenant_id == tenant_id))
                existing = await db.scalar(select(MarketingDelivery).where(
                    MarketingDelivery.tenant_id == tenant_id,
                    MarketingDelivery.idempotency_key == key))
                if existing and action == "split":
                    prior_selection = (existing.payload or {}).get("selection_snapshot", {})
                    if not isinstance(prior_selection, dict):
                        raise ValueError("invalid split selection snapshot")
                    next_step = int(prior_selection.get("next_step", next_step))
                if isinstance(next_step, bool) or next_step <= step_index or next_step > len(flow.steps):
                    raise ValueError("flow step transition is out of bounds")
                if not existing:
                    eligible, filter_reason = await flow_contact_eligibility(
                        db, tenant_id, flow, contact)
                    if not eligible:
                        skipped = MarketingDelivery(
                            id=uid(), tenant_id=tenant_id, flow_id=flow.id,
                            enrollment_id=enrollment.id, contact_id=contact.id,
                            channel=str(step.get("channel") or "email"),
                            action="skip", status="skipped_profile_filter",
                            idempotency_key=key,
                            payload={**step, "skip_reason": filter_reason},
                            consent_snapshot={"suppressed": True,
                                              "suppression_reason": filter_reason})
                        db.add(skipped)
                        created = skipped
                    elif action == "split":
                        selection = select_split_branch(step, contact, source_event)
                        selection["terminal"] = (
                            int(selection["next_step"]) >= len(flow.steps))
                        snapshot = {"selection_snapshot": selection,
                                    "step_index": step_index,
                                    "flow_step_count": len(flow.steps)}
                        delivery = MarketingDelivery(
                            id=uid(), tenant_id=tenant_id, flow_id=flow.id,
                            enrollment_id=enrollment.id,
                            contact_id=contact.id, channel="email",
                            action="split", status="applied",
                            idempotency_key=key, payload={**step, **snapshot},
                            consent_snapshot={
                                "split_selection": selection,
                                "source_event_id": selection["event_id"]})
                        db.add(delivery)
                        db.add(ErpAuditEvent(
                            tenant_id=tenant_id, actor_id="marketing_tick",
                            actor_kind="system", action="marketing.flow.split_selected",
                            entity_type="marketing_flow_enrollment",
                            entity_id=enrollment.id,
                            metadata_json={"flow_id": flow.id,
                                           "step_index": step_index,
                                           "selection_snapshot": selection}))
                        created = delivery
                        next_step = int(selection["next_step"])
                    elif action == "exit":
                        reason = str(step.get("reason") or "flow exit").strip()[:240]
                        delivery = MarketingDelivery(
                            id=uid(), tenant_id=tenant_id, flow_id=flow.id,
                            enrollment_id=enrollment.id,
                            contact_id=contact.id, channel="email",
                            action="exit", status="exited",
                            idempotency_key=key,
                            payload={**step, "exit_reason": reason},
                            consent_snapshot={"exit_reason": reason})
                        db.add(delivery)
                        db.add(ErpAuditEvent(
                            tenant_id=tenant_id, actor_id="marketing_tick",
                            actor_kind="system", action="marketing.flow.exited",
                            entity_type="marketing_flow_enrollment",
                            entity_id=enrollment.id,
                            metadata_json={"flow_id": flow.id,
                                           "step_index": step_index,
                                           "exit_reason": reason}))
                        created = delivery
                        enrollment.status = "exited"
                        enrollment.last_error = f"exit: {reason}"[:2000]
                        enrollment.failed_at = None
                        next_step = len(flow.steps)
                    else:
                        channel = step.get("channel", "email")
                        consent = await db.scalar(select(MarketingConsent).where(
                            MarketingConsent.tenant_id == tenant_id,
                            MarketingConsent.contact_id == contact.id,
                            MarketingConsent.channel == channel))
                        allowed, reason = channel_eligibility(
                            contact, consent, channel)
                        consent_status = consent.status if consent else "unsubscribed"
                        suppressed = action == "send" and not allowed
                        delivery_status = "suppressed" if suppressed else "queued"
                        if action == "tag":
                            tag = str(step.get("tag") or step.get("value")
                                      or step.get("template") or "").strip()[:48]
                            if tag:
                                contact.tags = list(dict.fromkeys(
                                    [*(contact.tags or []), tag]))
                            delivery_status = "applied"
                        elif action == "task":
                            db.add(CrmTask(
                                tenant_id=tenant_id, contact_id=contact.id,
                                task_type=str(step.get("task_type") or "marketing_follow_up")[:32],
                                priority=str(step.get("priority") or "normal")[:16],
                                note=str(step.get("note") or step.get("template") or "")[:2000]))
                            delivery_status = "applied"
                        provider_id = ""
                        if action == "send" and delivery_status == "queued":
                            delivery_status, provider_id = await _enqueue_marketing_send(
                                db, tenant_id=tenant_id, contact=contact,
                                channel=channel, idempotency_key=key,
                                subject=str(step.get("subject") or ""),
                                body=str(step.get("content") or
                                         step.get("template") or ""),
                                payload={"flow_id": flow.id,
                                         "enrollment_id": enrollment.id,
                                         "contact_id": contact.id,
                                         "step_index": step_index})
                        delivery = MarketingDelivery(
                            id=uid(), tenant_id=tenant_id, flow_id=flow.id,
                            enrollment_id=enrollment.id,
                            contact_id=contact.id, channel=channel,
                            action=action, status=delivery_status,
                            idempotency_key=key, payload=step,
                            provider=provider_id,
                            consent_snapshot={
                                "status": consent_status,
                                "source": consent.source if consent else "missing",
                                "suppressed": suppressed,
                                "suppression_reason": reason if suppressed else ""})
                        db.add(delivery)
                        created = delivery
                if action == "exit":
                    # The exit node is terminal even when a delivery row was
                    # already present after a retry.
                    enrollment.status = "exited"
                    exit_reason = str(
                        ((existing.payload if existing else {}) or {}).get(
                            "exit_reason") or step.get("reason") or "flow exit").strip()[:240]
                    enrollment.last_error = f"exit: {exit_reason}"[:2000]
                enrollment.current_step = next_step
                # Retry attempts are scoped to the current step. A successful
                # apply/skip must not consume the retry budget of later steps.
                enrollment.attempts = 0
                if enrollment.status != "exited":
                    enrollment.last_error = ""
                    enrollment.failed_at = None
                if enrollment.status == "exited":
                    pass
                elif enrollment.current_step >= len(flow.steps):
                    enrollment.status = "completed"
                else:
                    enrollment.next_run_at = now + timedelta(
                        minutes=_step_delay(flow.steps[enrollment.current_step]))
            if created is not None:
                made.append(created)
        except Exception as exc:  # retain an operator-visible retry state
            enrollment.last_attempt_at = now
            enrollment.attempts = attempt
            enrollment.last_error = str(exc)[:2000]
            if attempt >= max_attempts:
                enrollment.status = "failed"
                enrollment.failed_at = now
            else:
                enrollment.status = "active"
                enrollment.next_run_at = now + timedelta(
                    seconds=min(backoff_seconds * (2 ** (attempt - 1)), 86_400))
    await db.commit(); return made

async def advance_campaigns(db, tenant_id, now=None):
    now = now or datetime.now(timezone.utc).replace(tzinfo=None)
    rows = (await db.scalars(select(MarketingCampaign).where(
        MarketingCampaign.tenant_id == tenant_id,
        MarketingCampaign.status.in_(["scheduled", "active"])).with_for_update(
            skip_locked=True))).all()
    changed = 0
    for row in rows:
        if row.status == "scheduled" and row.starts_at and row.starts_at <= now:
            check = await campaign_preflight(db, tenant_id, row, now)
            if not check["ready"]:
                log.warning("scheduled campaign preflight failed campaign=%s errors=%s", row.id, check["errors"])
                continue
            try:
                await prepare_campaign_deliveries(db, tenant_id, row)
            except ValueError:
                continue
            row.status = "active"; changed += 1
        if row.status == "active" and row.ends_at and row.ends_at <= now: row.status = "completed"; changed += 1
    if changed: await db.commit()
    return changed


async def marketing_tick_loop(interval: float = 30.0) -> None:
    """Advance scheduled campaigns and execute due flow steps for all tenants."""
    import asyncio
    from MAPstore.core.database import session_for
    from MAPstore.core.db_bindings import ERP

    while True:
        try:
            async with session_for(ERP) as db:
                flow_tenants = set((await db.scalars(select(
                    MarketingFlow.tenant_id).where(
                        MarketingFlow.status == "active").distinct())).all())
                campaign_tenants = set((await db.scalars(select(
                    MarketingCampaign.tenant_id).where(
                        MarketingCampaign.status.in_(("scheduled", "active"))).distinct())).all())
                for tenant_id in flow_tenants | campaign_tenants:
                    try:
                        await advance_campaigns(db, tenant_id)
                        await run_tick(db, tenant_id)
                    except Exception:
                        await db.rollback()
                        log.exception("marketing tick failed tenant=%s",
                                      tenant_id)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("marketing tick discovery failed")
        await asyncio.sleep(max(5.0, interval))
