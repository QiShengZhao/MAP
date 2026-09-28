"""Marketing control plane API backed by the unified notification outbox."""
import csv
import io
import json
from datetime import datetime, timedelta, timezone
from typing import Literal
from uuid import uuid4
from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import case, select, update, func, or_
from sqlalchemy.exc import IntegrityError
from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ERP
from MAPstore.core.config import settings
from MAPstore.core.db_base import uid
from MAPstore.backend.domain.marketing_models import MarketingSegment, MarketingTemplate, MarketingTemplateRevision, MarketingCampaign, MarketingFlow, FlowEnrollment, MarketingEvent, MarketingDelivery, MarketingConsent, MarketingConsentHistory, MarketingProviderFeedbackReceipt
from MAPstore.backend.domain.erp_models import CrmContact, ErpAuditEvent
from MAPstore.services.shop_erp.audit import record_audit
from MAPstore.services.shop_erp.marketing_service import (segment_members,
    segment_contacts_statement, ingest_event,
    prepare_campaign_deliveries, campaign_preflight, run_tick,
    advance_campaigns, ALLOWED_TRIGGERS, FLOW_STATES, CAMPAIGN_STATES,
    SEGMENT_FIELDS, EVENT_PROPERTY_FIELDS, FLOW_SPLIT_MAX_BRANCHES,
    FLOW_SPLIT_MAX_RULES, FLOW_MAX_BRANCHES, FLOW_MAX_SPLIT_RULES_TOTAL,
    compile_segment_predicate, _campaign_audience,
    _public, apply_provider_feedback)

router = APIRouter(prefix="/v1/erp/marketing", tags=["erp-marketing"])
internal_router = APIRouter(prefix="/internal/erp/marketing",
                            tags=["internal-erp-marketing"])
db_dep = get_db_for(ERP)
admin = require_role("owner", "admin")

def _validated_rules(value: dict) -> dict:
    if not isinstance(value, dict):
        raise ValueError("rules must be an object")
    if set(value) - {"all", "any", "rules"}:
        raise ValueError("rules supports only all, any, and rules")
    if "all" in value and "rules" in value:
        raise ValueError("rules cannot contain both all and rules")
    all_rules = value.get("all", value.get("rules", []))
    any_rules = value.get("any", [])
    if not isinstance(all_rules, list) or not isinstance(any_rules, list):
        raise ValueError("segment all/any rules must be arrays")
    rules = all_rules + any_rules
    if len(rules) > 100:
        raise ValueError("segment supports at most 100 rules")
    for rule in rules:
        if not isinstance(rule, dict) or rule.get("field") not in SEGMENT_FIELDS:
            raise ValueError("invalid segment field")
        if set(rule) - {"field", "op", "operator", "value"}:
            raise ValueError("segment rule contains unsupported keys")
        if ("op" in rule and "operator" in rule
                and rule["op"] != rule["operator"]):
            raise ValueError("segment rule has conflicting operators")
        # Accept the first structured builder's legacy key, but persist and
        # evaluate the canonical contract used by the service.
        if "op" not in rule and "operator" in rule:
            rule["op"] = rule.pop("operator")
        if rule.get("op", "eq") not in {"eq", "neq", "contains", "in", "gt", "gte", "lt", "lte"}:
            raise ValueError("invalid segment operator")
    # Compile at write time so malformed persisted rules cannot later trigger
    # an unsafe/full-tenant fallback in list, preflight, or materialization.
    compile_segment_predicate(value, "sqlite")
    return value

class SegmentIn(BaseModel):
    name: str = Field(min_length=1, max_length=128); description: str = ""; rules: dict = Field(default_factory=dict); status: str = "active"

    @field_validator("rules")
    @classmethod
    def validate_rules(cls, value): return _validated_rules(value)
class SegmentPreviewIn(BaseModel):
    rules: dict = Field(default_factory=dict)

    @field_validator("rules")
    @classmethod
    def validate_rules(cls, value): return _validated_rules(value)
class TemplateIn(BaseModel):
    name: str = Field(min_length=1, max_length=160)
    channel: Literal["email", "whatsapp", "line"] = "email"
    subject: str = Field(default="", max_length=255)
    content: str = Field(default="", max_length=100_000)
    status: Literal["draft", "active", "archived"] = "active"
class TemplateRestoreIn(BaseModel):
    revision_id: str = Field(min_length=1, max_length=36)
class CampaignIn(BaseModel):
    name: str = Field(min_length=1, max_length=160); goal: Literal["awareness", "acquisition", "conversion", "revenue", "retention"] = "conversion"; channel: Literal["email", "whatsapp", "line"] = "email"; budget_cents: int = Field(0, ge=0); segment_id: str = Field(default="", max_length=36); exclude_segment_ids: list[str] = Field(default_factory=list); template_id: str = Field(default="", max_length=36); variants: list[dict] = Field(default_factory=list); holdout_bps: int = Field(0, ge=0, le=5000); frequency_cap_hours: int = Field(0, ge=0, le=8760); coupon_code: str = Field(default="", max_length=80); utm: dict = Field(default_factory=dict); starts_at: datetime | None = None; ends_at: datetime | None = None

    @field_validator("exclude_segment_ids")
    @classmethod
    def validate_exclude_segment_ids(cls, value):
        if len(value) > 15:
            raise ValueError("campaign supports at most 15 excluded segments")
        normalized = [str(item).strip() for item in value]
        if any(not item for item in normalized) or len(set(normalized)) != len(normalized):
            raise ValueError("campaign excluded segments must be unique ids")
        return normalized

    @field_validator("variants")
    @classmethod
    def validate_variants(cls, value):
        if not isinstance(value, list):
            raise ValueError("variants must be a list")
        if len(value) > 20:
            raise ValueError("campaign supports at most 20 variants")
        seen = set()
        total = 0
        normalized = []
        for variant in value:
            if not isinstance(variant, dict):
                raise ValueError("each variant must be an object")
            variant_id = str(variant.get("id") or "").strip()
            variant_name = str(variant.get("name") or "").strip()
            if not variant_id or not variant_name:
                raise ValueError("variant id and name are required")
            if len(variant_id) > 64 or len(variant_name) > 160:
                raise ValueError("variant id or name is too long")
            subject = variant.get("subject")
            content = variant.get("content")
            if subject is not None and not isinstance(subject, str):
                raise ValueError("variant subject must be a string")
            if content is not None and not isinstance(content, str):
                raise ValueError("variant content must be a string")
            if len(subject or "") > 255 or len(content or "") > 100_000:
                raise ValueError("variant subject or content is too long")
            if variant_id in seen:
                raise ValueError("variant ids must be unique")
            seen.add(variant_id)
            weight = variant.get("weight_bps")
            if isinstance(weight, bool) or not isinstance(weight, int):
                raise ValueError("variant weight_bps must be an integer")
            if weight < 0 or weight > 10000:
                raise ValueError("variant weight_bps out of range")
            total += weight
            normalized.append({**variant, "id": variant_id,
                               "name": variant_name,
                               "weight_bps": weight})
        if value and total != 10000:
            raise ValueError("variant weights must total 10000")
        return normalized
class FlowIn(BaseModel):
    name: str = Field(min_length=1, max_length=160); trigger: str; steps: list[dict] = Field(default_factory=list); status: str = "draft"; profile_rules: dict = Field(default_factory=dict); include_segment_id: str = Field(default="", max_length=36); exclude_segment_ids: list[str] = Field(default_factory=list); reentry_policy: Literal["once", "always", "after_delay"] = "always"; reentry_after_hours: int = Field(0, ge=0, le=8760); max_attempts: int = Field(5, ge=1, le=20); retry_backoff_seconds: int = Field(60, ge=1, le=86_400)

    @field_validator("profile_rules")
    @classmethod
    def validate_profile_rules(cls, value):
        return _validated_rules(value)

    @field_validator("exclude_segment_ids")
    @classmethod
    def validate_flow_exclude_ids(cls, value):
        if len(value) > 15:
            raise ValueError("flow supports at most 15 excluded segments")
        normalized = [str(item).strip() for item in value]
        if any(not item for item in normalized) or len(set(normalized)) != len(normalized):
            raise ValueError("flow excluded segments must be unique ids")
        return normalized

    @field_validator("reentry_after_hours")
    @classmethod
    def validate_reentry_delay(cls, value, info):
        if info.data.get("reentry_policy") == "after_delay" and value < 1:
            raise ValueError("after_delay reentry requires reentry_after_hours")
        return value

    @field_validator("steps")
    @classmethod
    def _validate_steps_value(cls, value):
        if len(value) > 50:
            raise ValueError("flow supports at most 50 steps")
        actions = {"send", "task", "tag", "coupon", "split", "exit"}
        operators = {"eq", "neq", "contains", "in", "gt", "gte", "lt", "lte"}
        total_branches = 0
        total_split_rules = 0

        def validate_event_rules(rules):
            if not isinstance(rules, dict) or set(rules) - {"all", "any", "rules"}:
                raise ValueError("split event_rules must use only all, any, and rules")
            if "all" in rules and "rules" in rules:
                raise ValueError("split event_rules cannot contain both all and rules")
            all_rules = rules.get("all", rules.get("rules", []))
            any_rules = rules.get("any", [])
            if not isinstance(all_rules, list) or not isinstance(any_rules, list):
                raise ValueError("split event_rules all/any must be arrays")
            if len(all_rules) + len(any_rules) > FLOW_SPLIT_MAX_RULES:
                raise ValueError("split supports at most 40 rules")
            for rule in [*all_rules, *any_rules]:
                if not isinstance(rule, dict) or set(rule) - {"field", "op", "operator", "value"}:
                    raise ValueError("invalid split event rule")
                if rule.get("field") not in EVENT_PROPERTY_FIELDS:
                    raise ValueError("event rule field is not allow-listed")
                if "op" in rule and "operator" in rule and rule["op"] != rule["operator"]:
                    raise ValueError("event rule has conflicting operators")
                op = rule.get("op", rule.get("operator", "eq"))
                if op not in operators:
                    raise ValueError("invalid event rule operator")
                if "value" not in rule:
                    raise ValueError("event rule value is required")
                rule_value = rule["value"]
                if isinstance(rule_value, dict) or isinstance(rule_value, set):
                    raise ValueError("event rule values cannot contain objects")
                if isinstance(rule_value, (list, tuple)):
                    if len(rule_value) > 20 or any(
                            isinstance(item, (dict, list, tuple, set))
                            for item in rule_value):
                        raise ValueError("event rule list value is too large or nested")
                elif not isinstance(rule_value, (str, int, float, bool)) and rule_value is not None:
                    raise ValueError("event rule value must be scalar or a flat list")
                if isinstance(rule_value, str) and len(rule_value) > 512:
                    raise ValueError("event rule value is too long")

        for index, step in enumerate(value):
            if not isinstance(step, dict) or step.get("action", "task") not in actions:
                raise ValueError("invalid flow step action")
            action = step.get("action", "task")
            if step.get("channel", "email") not in {"email", "whatsapp", "line"}:
                raise ValueError("invalid flow step channel")
            if action == "tag" and not str(
                    step.get("tag") or step.get("value") or
                    step.get("template") or "").strip():
                raise ValueError("tag step requires a tag value")
            try:
                delay = int(step.get("delay_minutes", 0) or 0)
            except (TypeError, ValueError) as exc:
                raise ValueError("delay_minutes must be an integer") from exc
            if delay < 0 or delay > 525_600:
                raise ValueError("delay_minutes out of range")
            if action == "exit":
                if set(step) - {"action", "delay_minutes", "reason"}:
                    raise ValueError("exit step contains unsupported keys")
                reason = str(step.get("reason") or "").strip()
                if not reason or len(reason) > 240:
                    raise ValueError("exit step requires a reason (max 240 chars)")
            if action == "split":
                if set(step) - {"action", "delay_minutes", "branches", "otherwise"}:
                    raise ValueError("split step contains unsupported keys")
                branches = step.get("branches")
                otherwise = step.get("otherwise")
                if not isinstance(branches, list) or not branches:
                    raise ValueError("split requires at least one branch")
                if len(branches) > FLOW_SPLIT_MAX_BRANCHES:
                    raise ValueError("split supports at most 10 branches")
                total_branches += len(branches)
                if total_branches > FLOW_MAX_BRANCHES:
                    raise ValueError("flow supports at most 50 split branches")
                if not isinstance(otherwise, dict) or set(otherwise) != {"next_step"}:
                    raise ValueError("split requires an otherwise next_step")
                seen_ids = set()
                rule_count = 0
                for branch in branches:
                    if not isinstance(branch, dict) or set(branch) - {"id", "profile_rules", "event_rules", "next_step"}:
                        raise ValueError("split branch contains unsupported keys")
                    branch_id = str(branch.get("id") or "").strip()
                    if not branch_id or len(branch_id) > 64 or branch_id in seen_ids:
                        raise ValueError("split branch ids must be unique and non-empty")
                    seen_ids.add(branch_id)
                    profile = branch.get("profile_rules", {})
                    _validated_rules(profile)
                    events = branch.get("event_rules", {})
                    validate_event_rules(events)
                    rule_count += (
                        len(profile.get("all", profile.get("rules", [])))
                        + len(profile.get("any", []))
                        + len(events.get("all", events.get("rules", [])))
                        + len(events.get("any", []))
                    )
                    target = branch.get("next_step")
                    if isinstance(target, bool) or not isinstance(target, int) or target <= index or target > len(value):
                        raise ValueError("split next_step must be a forward step index")
                target = otherwise.get("next_step")
                if isinstance(target, bool) or not isinstance(target, int) or target <= index or target > len(value):
                    raise ValueError("split otherwise next_step must be a forward step index")
                if rule_count > FLOW_SPLIT_MAX_RULES:
                    raise ValueError("split supports at most 40 rules")
                total_split_rules += rule_count
                if total_split_rules > FLOW_MAX_SPLIT_RULES_TOTAL:
                    raise ValueError("flow supports at most 200 split rules")
        return value
class EventIn(BaseModel):
    event_type: str = Field(min_length=1, max_length=48); customer_id: str = Field(default="", max_length=36); contact_id: str = Field(default="", max_length=36); session_id: str = Field(default="", max_length=64); order_id: str = Field(default="", max_length=36); campaign_id: str = Field(default="", max_length=36); event_key: str = Field(min_length=1, max_length=160); properties: dict = Field(default_factory=dict); occurred_at: datetime | None = None

    @field_validator("occurred_at")
    @classmethod
    def validate_occurred_at(cls, value):
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone")
        now = datetime.now(timezone.utc)
        if value > now + timedelta(minutes=5):
            raise ValueError("occurred_at cannot be more than 5 minutes in the future")
        if value < now - timedelta(days=365):
            raise ValueError("occurred_at cannot be older than 365 days")
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    @field_validator("properties")
    @classmethod
    def validate_properties_size(cls, value):
        if not isinstance(value, dict) or len(value) > 50:
            raise ValueError("event properties must have at most 50 keys")
        try:
            encoded = json.dumps(value, ensure_ascii=False,
                                 separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("event properties must be JSON-safe") from exc
        if len(encoded.encode("utf-8")) > 32_768:
            raise ValueError("event properties exceed 32 KiB")
        return value
class TransitionIn(BaseModel):
    action: str = Field(min_length=1, max_length=24)
    acknowledge_warnings: bool = False
class InternalEventIn(EventIn):
    tenant_id: str = Field(min_length=1, max_length=36)
    email: str = Field(default="", max_length=255)
    name: str = Field(default="", max_length=128)
class InternalEmailConsentIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=36)
    email: str = Field(min_length=3, max_length=255)
    status: str
    source: str = Field(default="storefront", max_length=80)


class ProviderFeedbackIn(BaseModel):
    """Normalized provider callback; public callers derive tenant from auth."""
    delivery_id: str = Field(min_length=1, max_length=36)
    contact_id: str = Field(min_length=1, max_length=36)
    channel: Literal["email", "whatsapp", "line"]
    provider: str = Field(min_length=1, max_length=32)
    provider_receipt: str = Field(min_length=1, max_length=255)
    event_key: str = Field(min_length=1, max_length=160)
    feedback_type: Literal["hard_bounce", "soft_bounce", "complaint"]
    details: dict = Field(default_factory=dict)
    occurred_at: datetime | None = None

    @field_validator("occurred_at")
    @classmethod
    def validate_occurred_at(cls, value):
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("occurred_at must include a timezone")
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    @field_validator("details")
    @classmethod
    def validate_details(cls, value):
        if not isinstance(value, dict) or len(value) > 30:
            raise ValueError(
                "feedback details must be an object with at most 30 keys")
        try:
            encoded = json.dumps(value, ensure_ascii=False,
                                 separators=(",", ":"), allow_nan=False)
        except (TypeError, ValueError) as exc:
            raise ValueError("feedback details must be JSON-safe") from exc
        if len(encoded.encode("utf-8")) > 16_384:
            raise ValueError("feedback details exceed 16 KiB")
        return value


class InternalProviderFeedbackIn(ProviderFeedbackIn):
    tenant_id: str = Field(min_length=1, max_length=36)

def verify_internal(request: Request,
                    x_internal_token: str = Header(default="")):
    from MAPstore.core.service_credentials import require_commerce_service_request
    require_commerce_service_request(request, x_internal_token)

def _contact_id(tenant_id: str, email: str) -> str:
    from uuid import NAMESPACE_URL, uuid5
    return str(uuid5(NAMESPACE_URL,
                     f"map:crm-contact:{tenant_id}:{email}"))

async def _resolve_marketing_contact(db, *, tenant_id: str, email: str,
                                     name: str = "", is_customer: bool = False,
                                     create_if_missing: bool = True
                                     ) -> CrmContact | None:
    normalized = (email or "").strip().lower()
    if not normalized or "@" not in normalized:
        return None
    # Contact identity is the serialization boundary for all marketing
    # associations.  Keep merged/archived identities out of resolution and
    # hold the row lock through the caller's transaction.
    matching_contacts = (await db.scalars(select(CrmContact).where(
        CrmContact.tenant_id == tenant_id,
        CrmContact.archived_at.is_(None),
        CrmContact.merged_into_id.is_(None),
        func.lower(CrmContact.email) == normalized).with_for_update())).all()
    # Duplicate active email identities are ambiguous.  In particular, do
    # not let any internal marketing write grant one by arbitrary row order
    # or create a third deterministic identity.
    if len(matching_contacts) > 1:
        return None
    contact = matching_contacts[0] if matching_contacts else None
    if contact:
        if is_customer and contact.lifecycle_stage != "customer":
            contact.lifecycle_stage = "customer"
            contact.segment = "buyer"
            contact.tags = list(dict.fromkeys([*(contact.tags or []),
                                               "shop_customer"]))
        return contact
    # Keep archived CRM records out of marketing and avoid recreating their
    # deterministic contact IDs. Only an explicit CRM restore re-enables them.
    archived = await db.scalar(select(CrmContact.id).where(
        CrmContact.tenant_id == tenant_id,
        or_(CrmContact.archived_at.is_not(None),
            CrmContact.merged_into_id.is_not(None)),
        func.lower(CrmContact.email) == normalized))
    if archived:
        return None
    if not create_if_missing:
        return None
    contact_id = _contact_id(tenant_id, normalized)
    try:
        # Email-derived IDs make first-touch newsletter/event races converge
        # on one CRM identity. The savepoint preserves the outer request when
        # another worker wins the insert.
        async with db.begin_nested():
            contact = CrmContact(
                id=contact_id, tenant_id=tenant_id,
                email=normalized,
                name=(name or normalized.split("@", 1)[0])[:128],
                status="active",
                segment="buyer" if is_customer else "subscriber",
                tags=["shop_customer" if is_customer else "marketing_contact"],
                lead_source="storefront",
                lifecycle_stage=("customer" if is_customer
                                 else "marketing_qualified"))
            db.add(contact)
            await db.flush()
    except IntegrityError:
        winners = (await db.scalars(select(CrmContact).where(
            CrmContact.tenant_id == tenant_id,
            CrmContact.archived_at.is_(None),
            CrmContact.merged_into_id.is_(None),
            func.lower(CrmContact.email) == normalized).with_for_update())).all()
        if len(winners) != 1:
            return None
        contact = winners[0]
    return contact

def _assert_state(value, allowed):
    if value not in allowed: raise HTTPException(422, f"invalid state: {value}")

def _audit(db, auth, *, action: str, entity_type: str, entity_id: str,
           before: dict | None = None, after: dict | None = None,
           metadata: dict | None = None):
    """Add the control-plane audit row to the caller's transaction."""
    def json_safe(value):
        if isinstance(value, datetime):
            return value.isoformat()
        if isinstance(value, dict):
            return {str(key): json_safe(item) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [json_safe(item) for item in value]
        return value
    record_audit(db, auth, action=action, entity_type=entity_type,
                 entity_id=str(entity_id or ""), before=json_safe(before or {}),
                 after=json_safe(after or {}), metadata=json_safe(metadata or {}))

def _parse_campaign_date(value: str, *, end: bool = False) -> datetime:
    raw = (value or "").strip()
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError as exc:
        raise HTTPException(422, "invalid campaign date range") from exc
    if len(raw) == 10 and end:
        parsed = parsed.replace(hour=23, minute=59, second=59,
                                microsecond=999999)
    return parsed.replace(tzinfo=None)


def _segment_statement(db, tenant_id: str, rules: dict):
    bind = db.get_bind()
    return segment_contacts_statement(
        tenant_id, rules, bind.dialect.name if bind else "sqlite")

async def _validate_campaign_template(db, tenant_id: str, template_id: str,
                                      channel: str):
    if not template_id:
        return None
    template = await db.scalar(select(MarketingTemplate).where(
        MarketingTemplate.id == template_id,
        MarketingTemplate.tenant_id == tenant_id))
    if not template:
        raise HTTPException(422, "template not found")
    if template.channel != channel:
        raise HTTPException(422, "template channel does not match campaign")
    if template.status != "active":
        raise HTTPException(422, "template is not active")
    return template


async def _validate_campaign_audience(db, tenant_id: str, req: CampaignIn):
    try:
        await _campaign_audience(db, tenant_id, req.segment_id,
                                 req.exclude_segment_ids)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc


async def _validate_flow_audience(db, tenant_id: str, req: FlowIn):
    bind = db.get_bind()
    try:
        compile_segment_predicate(
            req.profile_rules, bind.dialect.name if bind else "sqlite")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    ids = [item for item in [req.include_segment_id,
                             *req.exclude_segment_ids] if item]
    if req.include_segment_id and req.include_segment_id in req.exclude_segment_ids:
        raise HTTPException(422, "flow include segment cannot be excluded")
    if len(set(ids)) != len(ids):
        raise HTTPException(422, "flow segment ids must be unique")
    for segment_id in ids:
        segment = await db.scalar(select(MarketingSegment).where(
            MarketingSegment.id == segment_id,
            MarketingSegment.tenant_id == tenant_id))
        if not segment:
            raise HTTPException(422, "flow segment not found")
        if segment.status != "active":
            raise HTTPException(422, "flow segment is not active")
        try:
            compile_segment_predicate(
                segment.rules, bind.dialect.name if bind else "sqlite")
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc

async def _current_template_revision(db, template: MarketingTemplate):
    return await db.scalar(select(MarketingTemplateRevision).where(
        MarketingTemplateRevision.tenant_id == template.tenant_id,
        MarketingTemplateRevision.template_id == template.id,
        MarketingTemplateRevision.version == int(template.current_revision or 1)))

async def _supersede_campaign_plans(db, tenant_id: str, campaign) -> int:
    """Close only unexecuted plans for the campaign's current audience version."""
    version = int(campaign.audience_version or 1)
    payload_version = MarketingDelivery.payload["audience_version"].as_integer()
    result = await db.execute(update(MarketingDelivery).where(
        MarketingDelivery.tenant_id == tenant_id,
        MarketingDelivery.campaign_id == campaign.id,
        MarketingDelivery.status.in_(
            ("planned", "queued", "pending", "suppressed",
             "holdout", "frequency_capped")),
        # Missing/null JSON values are legacy rows and belong to the current
        # version, matching the former Python payload.get(..., version).
        or_(payload_version == version, payload_version.is_(None)),
    ).values(status="superseded"))
    changed = int(result.rowcount or 0)
    if changed:
        campaign.audience_version = version + 1
    return changed

@router.get("/overview")
async def overview(auth: AuthContext = Depends(get_auth), db=Depends(db_dep)):
    t = auth.tenant_id
    revenue_value = MarketingEvent.properties["revenue_cents"].as_integer()
    revenue = await db.scalar(select(func.coalesce(func.sum(revenue_value), 0)).where(
        MarketingEvent.tenant_id == t,
        MarketingEvent.campaign_id != "",
        MarketingEvent.event_type.in_(("conversion", "payment_success"))))
    recent = (await db.scalars(select(MarketingCampaign).where(
        MarketingCampaign.tenant_id == t).order_by(
            MarketingCampaign.updated_at.desc()).limit(5))).all()
    return {"segments": await db.scalar(select(func.count()).select_from(MarketingSegment).where(MarketingSegment.tenant_id == t)), "campaigns": await db.scalar(select(func.count()).select_from(MarketingCampaign).where(MarketingCampaign.tenant_id == t)), "active_campaigns": await db.scalar(select(func.count()).select_from(MarketingCampaign).where(MarketingCampaign.tenant_id == t, MarketingCampaign.status == "active")), "flows": await db.scalar(select(func.count()).select_from(MarketingFlow).where(MarketingFlow.tenant_id == t)), "active_flows": await db.scalar(select(func.count()).select_from(MarketingFlow).where(MarketingFlow.tenant_id == t, MarketingFlow.status == "active")), "audience_members": await db.scalar(select(func.count()).select_from(CrmContact).where(CrmContact.tenant_id == t, CrmContact.archived_at.is_(None), CrmContact.merged_into_id.is_(None))), "deliveries": await db.scalar(select(func.count()).select_from(MarketingDelivery).where(MarketingDelivery.tenant_id == t)), "attributed_revenue_cents": revenue, "delivery_mode": "provider_outbox", "recent_campaigns": [_public(row) for row in recent]}

@router.get("/audit")
async def marketing_audit(page: int = Query(1, ge=1),
                          page_size: int = Query(50, ge=1, le=200),
                          auth: AuthContext = Depends(admin), db=Depends(db_dep)):
    """Tenant-scoped marketing audit feed; never exposes other ERP domains."""
    stmt = select(ErpAuditEvent).where(
        ErpAuditEvent.tenant_id == auth.tenant_id,
        or_(ErpAuditEvent.action.like("marketing.%"),
            ErpAuditEvent.entity_type.like("marketing%")))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(
        ErpAuditEvent.created_at.desc(), ErpAuditEvent.id.desc()).offset(
            (page - 1) * page_size).limit(page_size))).all()
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "events": [{"id": row.id, "actor_id": row.actor_id,
                        "action": row.action, "entity_type": row.entity_type,
                        "entity_id": row.entity_id, "before": row.before_json,
                        "after": row.after_json, "metadata": row.metadata_json,
                        "created_at": row.created_at.isoformat()}
                       for row in rows]}

@router.get("/segments")
async def segments(page: int = Query(1, ge=1),
                   page_size: int = Query(50, ge=1, le=200),
                   auth: AuthContext = Depends(get_auth), db=Depends(db_dep)):
    base = select(MarketingSegment).where(
        MarketingSegment.tenant_id == auth.tenant_id)
    total = await db.scalar(select(func.count()).select_from(base.subquery()))
    rows = (await db.scalars(base.order_by(MarketingSegment.id.asc()).offset(
        (page - 1) * page_size).limit(page_size))).all()
    result = []
    for row in rows:
        try:
            stmt = _segment_statement(db, auth.tenant_id, row.rules)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        member_count = await db.scalar(select(func.count()).select_from(
            stmt.subquery()))
        result.append({**_public(row), "member_count": int(member_count or 0)})
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "segments": result}

@router.post("/segments")
async def create_segment(req: SegmentIn, auth: AuthContext = Depends(admin), db=Depends(db_dep)):
    _assert_state(req.status, {"active", "paused"})
    x = MarketingSegment(tenant_id=auth.tenant_id, **req.model_dump())
    db.add(x)
    await db.flush()
    _audit(db, auth, action="marketing.segment.created",
           entity_type="marketing_segment", entity_id=x.id, before={},
           after=_public(x))
    await db.commit()
    await db.refresh(x)
    return _public(x)

@router.get("/segments/{segment_id}/preview")
async def segment_preview(segment_id: str,
                          page: int = Query(1, ge=1),
                          page_size: int = Query(50, ge=1, le=200),
                          auth: AuthContext = Depends(get_auth),
                          db=Depends(db_dep)):
    seg = await db.scalar(select(MarketingSegment).where(
        MarketingSegment.id == segment_id,
        MarketingSegment.tenant_id == auth.tenant_id))
    if not seg:
        raise HTTPException(404, "segment not found")
    try:
        stmt = _segment_statement(db, auth.tenant_id, seg.rules)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    members = (await db.scalars(stmt.order_by(CrmContact.id.asc()).offset(
        (page - 1) * page_size).limit(page_size))).all()
    return {"segment": _public(seg), "count": int(total or 0),
            "total": int(total or 0), "page": page, "page_size": page_size,
            "members": [{"id": x.id, "email": x.email, "name": x.name,
                         "status": x.status, "updated_at": x.updated_at}
                        for x in members]}

@router.post("/segments/preview")
async def preview_rules(req: SegmentPreviewIn,
                        page: int = Query(1, ge=1),
                        page_size: int = Query(50, ge=1, le=200),
                        auth: AuthContext = Depends(get_auth), db=Depends(db_dep)):
    try:
        stmt = _segment_statement(db, auth.tenant_id, req.rules)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    members = (await db.scalars(stmt.order_by(CrmContact.id.asc()).offset(
        (page - 1) * page_size).limit(page_size))).all()
    return {"count": int(total or 0), "member_count": int(total or 0),
            "total": int(total or 0), "page": page, "page_size": page_size,
            "members": [{"id": row.id, "email": row.email,
                         "name": row.name, "status": row.status,
                         "updated_at": row.updated_at} for row in members]}

@router.get("/segments/{segment_id}/members")
async def segment_members_api(segment_id: str,
                              page: int = Query(1, ge=1),
                              page_size: int = Query(50, ge=1, le=200),
                              auth: AuthContext = Depends(get_auth),
                              db=Depends(db_dep)):
    return await segment_preview(segment_id, page, page_size, auth, db)

@router.patch("/segments/{segment_id}")
@router.put("/segments/{segment_id}")
async def update_segment(segment_id: str, req: SegmentIn, auth: AuthContext = Depends(admin), db=Depends(db_dep)):
    _assert_state(req.status, {"active", "paused"}); x = await db.scalar(select(MarketingSegment).where(MarketingSegment.id == segment_id, MarketingSegment.tenant_id == auth.tenant_id))
    if not x: raise HTTPException(404, "segment not found")
    before = _public(x)
    for k, v in req.model_dump().items(): setattr(x, k, v)
    _audit(db, auth, action="marketing.segment.updated",
           entity_type="marketing_segment", entity_id=x.id, before=before,
           after=_public(x))
    await db.commit(); return _public(x)

@router.delete("/segments/{segment_id}")
async def delete_segment(segment_id: str, auth: AuthContext = Depends(admin), db=Depends(db_dep)):
    x = await db.scalar(select(MarketingSegment).where(MarketingSegment.id == segment_id, MarketingSegment.tenant_id == auth.tenant_id))
    if not x: raise HTTPException(404, "segment not found")
    if await db.scalar(select(MarketingCampaign.id).where(
            MarketingCampaign.tenant_id == auth.tenant_id,
            MarketingCampaign.segment_id == segment_id).limit(1)):
        raise HTTPException(409, "segment is used by a campaign")
    campaigns_with_exclusion = (await db.scalars(select(MarketingCampaign).where(
        MarketingCampaign.tenant_id == auth.tenant_id))).all()
    if any(segment_id in (row.exclude_segment_ids or [])
           for row in campaigns_with_exclusion):
        raise HTTPException(409, "segment is excluded by a campaign")
    flows_with_exclusion = (await db.scalars(select(MarketingFlow).where(
        MarketingFlow.tenant_id == auth.tenant_id))).all()
    if any(row.include_segment_id == segment_id or
           segment_id in (row.exclude_segment_ids or [])
           for row in flows_with_exclusion):
        raise HTTPException(409, "segment is used by a flow")
    before = _public(x)
    await db.delete(x)
    _audit(db, auth, action="marketing.segment.deleted",
           entity_type="marketing_segment", entity_id=x.id, before=before,
           after={})
    await db.commit()
    return {"deleted": True}

@router.get("/templates")
async def templates(auth: AuthContext = Depends(get_auth), db=Depends(db_dep)):
    rows = (await db.scalars(select(MarketingTemplate).where(
        MarketingTemplate.tenant_id == auth.tenant_id).order_by(
            MarketingTemplate.updated_at.desc()))).all()
    return {"templates": [_public(row) for row in rows]}

@router.post("/templates")
async def create_template(req: TemplateIn, auth: AuthContext = Depends(admin),
                          db=Depends(db_dep)):
    duplicate = await db.scalar(select(MarketingTemplate.id).where(
        MarketingTemplate.tenant_id == auth.tenant_id,
        MarketingTemplate.name == req.name).limit(1))
    if duplicate:
        raise HTTPException(409, "template name already exists")
    row = MarketingTemplate(tenant_id=auth.tenant_id, **req.model_dump())
    db.add(row)
    await db.flush()
    revision = MarketingTemplateRevision(
        tenant_id=auth.tenant_id, template_id=row.id, version=1,
        channel=row.channel, subject=row.subject, content=row.content,
        source="create", created_by=auth.user_id)
    db.add(revision)
    await db.flush()
    _audit(db, auth, action="marketing.template.created",
           entity_type="marketing_template", entity_id=row.id, before={},
           after={**_public(row), "revision_id": revision.id,
                  "revision_version": revision.version})
    await db.commit()
    await db.refresh(row)
    return _public(row)

@router.put("/templates/{template_id}")
@router.patch("/templates/{template_id}")
async def update_template(template_id: str, req: TemplateIn,
                           auth: AuthContext = Depends(admin), db=Depends(db_dep)):
    row = await db.scalar(select(MarketingTemplate).where(
        MarketingTemplate.id == template_id,
        MarketingTemplate.tenant_id == auth.tenant_id).with_for_update())
    if not row:
        raise HTTPException(404, "template not found")
    before = _public(row)
    referenced_campaigns = (await db.scalars(select(MarketingCampaign).where(
        MarketingCampaign.tenant_id == auth.tenant_id,
        MarketingCampaign.template_id == template_id))).all()
    if any(campaign.status in {"scheduled", "active"}
           for campaign in referenced_campaigns):
        raise HTTPException(
            409, "pause active or scheduled campaigns before editing template")
    if referenced_campaigns and row.channel != req.channel:
        raise HTTPException(
            409, "detach template from campaigns before changing its channel")
    duplicate = await db.scalar(select(MarketingTemplate.id).where(
        MarketingTemplate.tenant_id == auth.tenant_id,
        MarketingTemplate.name == req.name,
        MarketingTemplate.id != template_id).limit(1))
    if duplicate:
        raise HTTPException(409, "template name already exists")
    content_changed = (row.subject != req.subject or row.content != req.content
                       or row.channel != req.channel)
    revision = None
    if content_changed:
        next_version = int(row.current_revision or 1) + 1
        revision = MarketingTemplateRevision(
            tenant_id=auth.tenant_id, template_id=row.id, version=next_version,
            channel=req.channel, subject=req.subject, content=req.content,
            source="update", created_by=auth.user_id)
        db.add(revision)
        row.current_revision = next_version
        await db.flush()
    for key, value in req.model_dump().items():
        setattr(row, key, value)
    _audit(db, auth, action="marketing.template.updated",
           entity_type="marketing_template", entity_id=row.id, before=before,
           after={**_public(row), **({"revision_id": revision.id,
                                     "revision_version": revision.version}
                                    if revision else {})})
    await db.commit()
    await db.refresh(row)
    return _public(row)

@router.delete("/templates/{template_id}")
async def delete_template(template_id: str, auth: AuthContext = Depends(admin),
                           db=Depends(db_dep)):
    row = await db.scalar(select(MarketingTemplate).where(
        MarketingTemplate.id == template_id,
        MarketingTemplate.tenant_id == auth.tenant_id))
    if not row:
        raise HTTPException(404, "template not found")
    referenced = await db.scalar(select(MarketingCampaign.id).where(
        MarketingCampaign.tenant_id == auth.tenant_id,
        MarketingCampaign.template_id == template_id).limit(1))
    if referenced:
        raise HTTPException(409, "template is used by a campaign")
    before = _public(row)
    await db.delete(row)
    _audit(db, auth, action="marketing.template.deleted",
           entity_type="marketing_template", entity_id=row.id, before=before,
           after={})
    await db.commit()
    return {"deleted": True}

@router.get("/templates/{template_id}/revisions")
async def template_revisions(template_id: str,
                             auth: AuthContext = Depends(get_auth),
                             db=Depends(db_dep)):
    if not await db.scalar(select(MarketingTemplate.id).where(
            MarketingTemplate.id == template_id,
            MarketingTemplate.tenant_id == auth.tenant_id)):
        raise HTTPException(404, "template not found")
    rows = (await db.scalars(select(MarketingTemplateRevision).where(
        MarketingTemplateRevision.template_id == template_id,
        MarketingTemplateRevision.tenant_id == auth.tenant_id).order_by(
            MarketingTemplateRevision.version.desc()))).all()
    return {"revisions": [_public(row) for row in rows]}

@router.post("/templates/{template_id}/revisions/{revision_id}/restore")
async def restore_template(template_id: str, revision_id: str,
                           auth: AuthContext = Depends(admin),
                           db=Depends(db_dep)):
    row = await db.scalar(select(MarketingTemplate).where(
        MarketingTemplate.id == template_id,
        MarketingTemplate.tenant_id == auth.tenant_id).with_for_update())
    if not row:
        raise HTTPException(404, "template not found")
    selected = await db.scalar(select(MarketingTemplateRevision).where(
        MarketingTemplateRevision.id == revision_id,
        MarketingTemplateRevision.template_id == template_id,
        MarketingTemplateRevision.tenant_id == auth.tenant_id))
    if not selected:
        raise HTTPException(404, "template revision not found")
    if selected.channel != row.channel and await db.scalar(
            select(MarketingCampaign.id).where(
                MarketingCampaign.tenant_id == auth.tenant_id,
                MarketingCampaign.template_id == template_id).limit(1)):
        raise HTTPException(
            409, "cannot restore a different channel while campaigns reference template")
    before = _public(row)
    next_version = int(row.current_revision or 1) + 1
    revision = MarketingTemplateRevision(
        tenant_id=auth.tenant_id, template_id=row.id, version=next_version,
        channel=selected.channel, subject=selected.subject,
        content=selected.content, source="restore", created_by=auth.user_id)
    db.add(revision)
    row.channel, row.subject, row.content = (selected.channel, selected.subject,
                                              selected.content)
    row.current_revision = next_version
    await db.flush()
    _audit(db, auth, action="marketing.template.restored",
           entity_type="marketing_template", entity_id=row.id, before=before,
           after={**_public(row), "revision_id": revision.id,
                  "revision_version": revision.version},
           metadata={"restored_from_revision_id": selected.id,
                     "restored_from_version": selected.version})
    await db.commit()
    await db.refresh(row)
    return _public(row)

@router.post("/templates/{template_id}/restore")
async def restore_template_body(template_id: str, req: TemplateRestoreIn,
                                auth: AuthContext = Depends(admin),
                                db=Depends(db_dep)):
    return await restore_template(template_id, req.revision_id, auth, db)

@router.get("/campaigns")
async def campaigns(
    status: str = Query(""), channel: str = Query(""),
    from_date: str = Query(""), to_date: str = Query(""),
    page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth), db=Depends(db_dep),
):
    stmt = select(MarketingCampaign).where(
        MarketingCampaign.tenant_id == auth.tenant_id)
    if status:
        stmt = stmt.where(MarketingCampaign.status == status)
    if channel:
        stmt = stmt.where(MarketingCampaign.channel == channel)
    from_dt = _parse_campaign_date(from_date) if from_date else None
    to_dt = _parse_campaign_date(to_date, end=True) if to_date else None
    if from_dt:
        stmt = stmt.where(MarketingCampaign.ends_at.is_(None) |
                          (MarketingCampaign.ends_at >= from_dt))
    if to_dt:
        stmt = stmt.where(MarketingCampaign.starts_at.is_(None) |
                          (MarketingCampaign.starts_at <= to_dt))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(
        MarketingCampaign.starts_at.asc().nulls_last(),
        MarketingCampaign.updated_at.desc(), MarketingCampaign.id.asc()).offset(
            (page - 1) * page_size).limit(page_size))).all()
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "campaigns": [_public(x) for x in rows]}

@router.post("/campaigns")
async def create_campaign(req: CampaignIn, auth: AuthContext = Depends(admin), db=Depends(db_dep)):
    if req.ends_at and req.starts_at and req.ends_at <= req.starts_at: raise HTTPException(422, "ends_at must be after starts_at")
    await _validate_campaign_audience(db, auth.tenant_id, req)
    template = await _validate_campaign_template(db, auth.tenant_id,
                                                 req.template_id, req.channel)
    body = req.model_dump()
    body["template_revision_id"] = ""
    if template:
        revision = await _current_template_revision(db, template)
        if not revision:
            raise HTTPException(422, "template revision not found")
        body["template_revision_id"] = revision.id
    x = MarketingCampaign(tenant_id=auth.tenant_id, **body)
    db.add(x)
    await db.flush()
    _audit(db, auth, action="marketing.campaign.created",
           entity_type="marketing_campaign", entity_id=x.id, before={},
           after=_public(x))
    await db.commit()
    await db.refresh(x)
    return _public(x)

@router.put("/campaigns/{campaign_id}")
async def update_campaign(campaign_id: str, req: CampaignIn, auth: AuthContext = Depends(admin), db=Depends(db_dep)):
    x = await db.scalar(select(MarketingCampaign).where(MarketingCampaign.id == campaign_id, MarketingCampaign.tenant_id == auth.tenant_id))
    if not x: raise HTTPException(404, "campaign not found")
    if x.status not in {"draft", "paused"}:
        raise HTTPException(409, "pause campaign before editing")
    if req.ends_at and req.starts_at and req.ends_at <= req.starts_at: raise HTTPException(422, "ends_at must be after starts_at")
    await _validate_campaign_audience(db, auth.tenant_id, req)
    template = await _validate_campaign_template(db, auth.tenant_id,
                                                 req.template_id, req.channel)
    template_revision_id = ""
    if template:
        revision = await _current_template_revision(db, template)
        if not revision:
            raise HTTPException(422, "template revision not found")
        template_revision_id = revision.id
    before = _public(x)
    version_before = int(x.audience_version or 1)
    superseded = await _supersede_campaign_plans(db, auth.tenant_id, x)

    for key, value in req.model_dump().items(): setattr(x, key, value)
    x.template_revision_id = template_revision_id
    if not superseded and int(x.audience_version or 1) == version_before:
        x.audience_version = version_before + 1
    _audit(db, auth, action="marketing.campaign.updated",
           entity_type="marketing_campaign", entity_id=x.id, before=before,
           after=_public(x))
    await db.commit(); await db.refresh(x); return _public(x)

@router.delete("/campaigns/{campaign_id}")
async def delete_campaign(campaign_id: str, auth: AuthContext = Depends(admin),
                          db=Depends(db_dep)):
    x = await db.scalar(select(MarketingCampaign).where(
        MarketingCampaign.id == campaign_id,
        MarketingCampaign.tenant_id == auth.tenant_id))
    if not x:
        raise HTTPException(404, "campaign not found")
    if x.status not in {"draft", "paused"}:
        raise HTTPException(409, "pause campaign before deleting")
    if await db.scalar(select(MarketingDelivery.id).where(
            MarketingDelivery.tenant_id == auth.tenant_id,
            MarketingDelivery.campaign_id == campaign_id).limit(1)):
        raise HTTPException(409, "campaign has delivery plans")
    before = _public(x)
    await db.delete(x)
    _audit(db, auth, action="marketing.campaign.deleted",
           entity_type="marketing_campaign", entity_id=x.id, before=before,
           after={})
    await db.commit()
    return {"deleted": True}

@router.post("/campaigns/{campaign_id}/clone")
async def clone_campaign(campaign_id: str, auth: AuthContext = Depends(admin),
                         db=Depends(db_dep)):
    source = await db.scalar(select(MarketingCampaign).where(
        MarketingCampaign.id == campaign_id,
        MarketingCampaign.tenant_id == auth.tenant_id))
    if not source:
        raise HTTPException(404, "campaign not found")
    # A random copy token avoids the read-then-write naming race when two
    # operators clone the same campaign concurrently.
    suffix_text = f" (Copy {uuid4().hex[:12]})"
    candidate = f"{source.name[:160 - len(suffix_text)]}{suffix_text}"
    clone = MarketingCampaign(
        tenant_id=auth.tenant_id,
        name=candidate,
        goal=source.goal,
        channel=source.channel,
        budget_cents=source.budget_cents,
        audience_version=1,
        status="draft",
        starts_at=source.starts_at,
        ends_at=source.ends_at,
        segment_id=source.segment_id or "",
        exclude_segment_ids=list(source.exclude_segment_ids or []),
        template_id=source.template_id or "",
        template_revision_id=source.template_revision_id or "",
        variants=list(source.variants or []),
        holdout_bps=int(source.holdout_bps or 0),
        frequency_cap_hours=int(source.frequency_cap_hours or 0),
        coupon_code=source.coupon_code or "",
        utm=dict(source.utm or {}),
    )
    db.add(clone)
    await db.flush()
    _audit(db, auth, action="marketing.campaign.cloned",
           entity_type="marketing_campaign", entity_id=clone.id,
           before=_public(source), after=_public(clone),
           metadata={"source_campaign_id": source.id})
    await db.commit()
    await db.refresh(clone)
    return _public(clone)

@router.get("/campaigns/{campaign_id}/preflight")
async def campaign_preflight_api(campaign_id: str,
                                 auth: AuthContext = Depends(get_auth),
                                 db=Depends(db_dep)):
    campaign = await db.scalar(select(MarketingCampaign).where(
        MarketingCampaign.id == campaign_id,
        MarketingCampaign.tenant_id == auth.tenant_id))
    if not campaign:
        raise HTTPException(404, "campaign not found")
    return await campaign_preflight(db, auth.tenant_id, campaign)

@router.post("/campaigns/{campaign_id}/transition")
async def campaign_transition(campaign_id: str, req: TransitionIn, auth: AuthContext = Depends(admin), db=Depends(db_dep)):
    status = {"activate": "active", "pause": "paused", "complete": "completed", "archive": "archived"}.get(req.action, req.action)
    _assert_state(status, CAMPAIGN_STATES); x = await db.scalar(select(MarketingCampaign).where(MarketingCampaign.id == campaign_id, MarketingCampaign.tenant_id == auth.tenant_id).with_for_update())
    if not x: raise HTTPException(404, "campaign not found")
    if x.status in {"completed", "archived"} and status not in {"archived"}: raise HTTPException(409, "terminal campaign")
    if status == "active":
        now = datetime.utcnow()
        check = await campaign_preflight(db, auth.tenant_id, x, now)
        if not check["ready"]:
            raise HTTPException(422, {"message": "campaign preflight failed",
                                      "errors": check["errors"],
                                      "warnings": check["warnings"],
                                      "stats": {key: check[key] for key in (
                                          "audience", "eligible", "suppressed",
                                          "missing_route", "holdout",
                                          "frequency_cap")}})
        if check["warnings"] and not req.acknowledge_warnings:
            raise HTTPException(409, {"message": "campaign preflight warnings require acknowledgement",
                                      "errors": check["errors"],
                                      "warnings": check["warnings"],
                                      "stats": {key: check[key] for key in (
                                          "audience", "eligible", "suppressed",
                                          "missing_route", "holdout",
                                          "frequency_cap")}})
        if x.starts_at and x.starts_at > now:
            status = "scheduled"
        else:
            try:
                await prepare_campaign_deliveries(db, auth.tenant_id, x)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
    before = _public(x)
    if status in {"paused", "archived"}:
        await _supersede_campaign_plans(db, auth.tenant_id, x)
    x.status = status
    _audit(db, auth, action="marketing.campaign.transitioned",
           entity_type="marketing_campaign", entity_id=x.id, before=before,
           after=_public(x), metadata={"requested_action": req.action})
    await db.commit()
    return _public(x)

@router.get("/campaigns/{campaign_id}/metrics")
async def campaign_metrics(campaign_id: str, auth: AuthContext = Depends(get_auth), db=Depends(db_dep)):
    c = await db.scalar(select(MarketingCampaign).where(MarketingCampaign.id == campaign_id, MarketingCampaign.tenant_id == auth.tenant_id))
    if not c: raise HTTPException(404, "campaign not found")
    event_rows = (await db.execute(select(
        MarketingEvent.event_type, func.count(MarketingEvent.id)).where(
            MarketingEvent.tenant_id == auth.tenant_id,
            MarketingEvent.campaign_id == campaign_id).group_by(
                MarketingEvent.event_type))).all()
    event_counts = {str(event_type): int(count or 0)
                    for event_type, count in event_rows}
    counts = {k: event_counts.get(k, 0)
              for k in ("sent", "delivered", "open", "click")}
    counts["conversion"] = event_counts.get("conversion", 0) + \
        event_counts.get("payment_success", 0)
    delivery_rows = (await db.execute(select(
        MarketingDelivery.status, func.count(MarketingDelivery.id)).where(
            MarketingDelivery.tenant_id == auth.tenant_id,
            MarketingDelivery.campaign_id == campaign_id).group_by(
                MarketingDelivery.status))).all()
    delivery_counts = {str(status): int(count or 0)
                       for status, count in delivery_rows}
    planned = (delivery_counts.get("queued", 0)
               + delivery_counts.get("provider_unavailable", 0))
    suppressed = delivery_counts.get("suppressed", 0)
    holdout = delivery_counts.get("holdout", 0)
    frequency_capped = delivery_counts.get("frequency_capped", 0)
    hard_bounce = delivery_counts.get("hard_bounce", 0)
    soft_bounce = delivery_counts.get("soft_bounce", 0)
    complaint = delivery_counts.get("complaint", 0)
    delivery_attempts = max(
        counts["sent"],
        sum(delivery_counts.get(status, 0) for status in (
            "sending", "sent", "delivered", "hard_bounce",
            "soft_bounce", "complaint",
        )),
    )
    revenue_value = MarketingEvent.properties["revenue_cents"].as_integer()
    revenue = int(await db.scalar(select(func.coalesce(
        func.sum(revenue_value), 0)).where(
        MarketingEvent.tenant_id == auth.tenant_id,
        MarketingEvent.campaign_id == campaign_id,
        MarketingEvent.event_type.in_(("conversion", "payment_success")))) or 0)
    sent = counts["sent"]
    metrics = {**counts, "planned": planned, "suppressed": suppressed,
               "holdout": holdout, "frequency_capped": frequency_capped,
               "hard_bounce": hard_bounce, "soft_bounce": soft_bounce,
               "complaint": complaint,
               "delivery_attempts": delivery_attempts,
               "delivery_mode": "provider_outbox",
               "revenue_cents": revenue,
               "open_rate": counts["open"] / sent if sent else 0,
               "click_rate": counts["click"] / sent if sent else 0,
               "conversion_rate": counts["conversion"] / sent if sent else 0,
               "hard_bounce_rate": hard_bounce / delivery_attempts
               if delivery_attempts else 0,
               "soft_bounce_rate": soft_bounce / delivery_attempts
               if delivery_attempts else 0,
               "bounce_rate": (hard_bounce + soft_bounce) /
               delivery_attempts if delivery_attempts else 0,
               "complaint_rate": complaint / delivery_attempts
               if delivery_attempts else 0,
               "cpa_cents": c.budget_cents / counts["conversion"]
               if counts["conversion"] else 0,
               "roas": revenue / c.budget_cents if c.budget_cents else 0}
    return metrics

@router.get("/campaigns/{campaign_id}/variant-metrics")
async def campaign_variant_metrics(campaign_id: str,
                                   auth: AuthContext = Depends(get_auth),
                                   db=Depends(db_dep)):
    campaign = await db.scalar(select(MarketingCampaign).where(
        MarketingCampaign.id == campaign_id,
        MarketingCampaign.tenant_id == auth.tenant_id))
    if not campaign:
        raise HTTPException(404, "campaign not found")
    delivery_variant = MarketingDelivery.payload["variant_id"].as_string()
    delivery_rows = (await db.execute(select(
        delivery_variant.label("variant_id"), MarketingDelivery.status,
        func.count(MarketingDelivery.id)).where(
            MarketingDelivery.tenant_id == auth.tenant_id,
            MarketingDelivery.campaign_id == campaign_id).group_by(
                delivery_variant, MarketingDelivery.status))).all()
    event_variant = MarketingEvent.properties["variant_id"].as_string()
    event_revenue = MarketingEvent.properties["revenue_cents"].as_integer()
    event_rows = (await db.execute(select(
        event_variant.label("variant_id"), MarketingEvent.event_type,
        func.count(MarketingEvent.id),
        func.coalesce(func.sum(event_revenue), 0)).where(
            MarketingEvent.tenant_id == auth.tenant_id,
            MarketingEvent.campaign_id == campaign_id,
            MarketingEvent.event_type.in_((
                "sent", "delivered", "open", "click", "conversion",
                "payment_success"))).group_by(
                    event_variant, MarketingEvent.event_type))).all()
    configured = campaign.variants if isinstance(campaign.variants, list) else []
    metrics = {}
    for variant in configured:
        if not isinstance(variant, dict):
            continue
        variant_id = str(variant.get("id") or "")
        metrics[variant_id] = {
            "id": variant_id,
            "name": variant.get("name", ""),
            "weight_bps": int(variant.get("weight_bps", 0) or 0),
            "planned": 0, "suppressed": 0, "frequency_capped": 0,
            "holdout": 0, "sent": 0, "delivered": 0,
            "hard_bounce": 0, "soft_bounce": 0, "complaint": 0,
            "delivery_attempts": 0,
            "open": 0, "click": 0, "conversion": 0,
            "revenue_cents": 0,
        }
    # Keep assignments that came from a delivery even if a legacy campaign
    # has no configured variants; this makes the endpoint useful during a
    # gradual rollout and does not leak events across tenants.
    for variant_value, status, count in delivery_rows:
        variant_id = str(variant_value or "")
        if variant_id not in metrics:
            metrics[variant_id] = {
                "id": variant_id, "name": "", "weight_bps": 0,
                "planned": 0, "suppressed": 0, "frequency_capped": 0,
                "holdout": 0, "sent": 0, "delivered": 0,
                "hard_bounce": 0, "soft_bounce": 0, "complaint": 0,
                "delivery_attempts": 0,
                "open": 0, "click": 0, "conversion": 0,
                "revenue_cents": 0,
            }
        bucket = metrics[variant_id]
        metric_key = {"dry_run": "planned", "suppressed": "suppressed",
                      "frequency_capped": "frequency_capped",
                      "holdout": "holdout", "hard_bounce": "hard_bounce",
                      "soft_bounce": "soft_bounce",
                      "complaint": "complaint"}.get(str(status))
        if metric_key:
            bucket[metric_key] += int(count or 0)
        if str(status) in {"sending", "sent", "delivered", "hard_bounce",
                           "soft_bounce", "complaint"}:
            bucket["delivery_attempts"] += int(count or 0)
    for variant_value, event_type, count, revenue in event_rows:
        variant_id = str(variant_value or "")
        if variant_id not in metrics:
            continue
        bucket = metrics[variant_id]
        if event_type == "open":
            bucket["open"] += int(count or 0)
        elif event_type == "click":
            bucket["click"] += int(count or 0)
        elif event_type in {"conversion", "payment_success"}:
            bucket["conversion"] += int(count or 0)
            bucket["revenue_cents"] += int(revenue or 0)
        elif event_type in {"sent", "delivered"}:
            bucket[event_type] += int(count or 0)
    for bucket in metrics.values():
        attempts = max(bucket["sent"], bucket["delivery_attempts"])
        bucket["delivery_attempts"] = attempts
        bucket["bounce_rate"] = (
            bucket["hard_bounce"] + bucket["soft_bounce"]
        ) / attempts if attempts else 0
        bucket["complaint_rate"] = (
            bucket["complaint"] / attempts if attempts else 0
        )
    return {"campaign_id": campaign_id, "variants": list(metrics.values()),
            "truncated": False}

@router.get("/campaigns/{campaign_id}/deliveries")
async def campaign_deliveries(campaign_id: str, status: str = "",
                              page: int = Query(1, ge=1),
                              page_size: int = Query(50, ge=1, le=200),
                              auth: AuthContext = Depends(get_auth),
                              db=Depends(db_dep)):
    campaign = await db.scalar(select(MarketingCampaign.id).where(
        MarketingCampaign.tenant_id == auth.tenant_id,
        MarketingCampaign.id == campaign_id))
    if not campaign:
        raise HTTPException(404, "campaign not found")
    stmt = select(MarketingDelivery).where(
        MarketingDelivery.tenant_id == auth.tenant_id,
        MarketingDelivery.campaign_id == campaign_id)
    if status:
        stmt = stmt.where(MarketingDelivery.status == status)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(
        MarketingDelivery.created_at.desc()).offset(
            (page - 1) * page_size).limit(page_size))).all()
    contact_ids = {row.contact_id for row in rows}
    contacts = {row.id: row for row in (await db.scalars(
        select(CrmContact).where(
            CrmContact.tenant_id == auth.tenant_id,
            CrmContact.id.in_(contact_ids),
            CrmContact.archived_at.is_(None)))).all()} if contact_ids else {}
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "deliveries": [{**_public(row),
                "contact": {"id": contact.id, "name": contact.name,
                            "email": contact.email} if (
                                contact := contacts.get(row.contact_id)) else None}
                for row in rows]}

@router.get("/flows")
async def flows(page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                auth: AuthContext = Depends(get_auth), db=Depends(db_dep)):
    stmt = select(MarketingFlow).where(
        MarketingFlow.tenant_id == auth.tenant_id)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(
        MarketingFlow.updated_at.desc().nulls_last(),
        MarketingFlow.id.asc()).offset((page - 1) * page_size).limit(
            page_size))).all()
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "flows": [_public(x) for x in rows]}

@router.post("/flows")
async def create_flow(req: FlowIn, auth: AuthContext = Depends(admin), db=Depends(db_dep)):
    if req.trigger not in ALLOWED_TRIGGERS: raise HTTPException(422, "unsupported trigger")
    if req.status == "active" and not req.steps: raise HTTPException(422, "active flow requires at least one step")
    _assert_state(req.status, FLOW_STATES)
    await _validate_flow_audience(db, auth.tenant_id, req)
    x = MarketingFlow(tenant_id=auth.tenant_id, **req.model_dump())
    db.add(x)
    await db.flush()
    _audit(db, auth, action="marketing.flow.created",
           entity_type="marketing_flow", entity_id=x.id, before={},
           after=_public(x))
    await db.commit()
    await db.refresh(x)
    return _public(x)

@router.put("/flows/{flow_id}")
async def update_flow(flow_id: str, req: FlowIn, auth: AuthContext = Depends(admin), db=Depends(db_dep)):
    if req.trigger not in ALLOWED_TRIGGERS: raise HTTPException(422, "unsupported trigger")
    _assert_state(req.status, FLOW_STATES)
    await _validate_flow_audience(db, auth.tenant_id, req)
    x = await db.scalar(select(MarketingFlow).where(MarketingFlow.id == flow_id, MarketingFlow.tenant_id == auth.tenant_id))
    if not x: raise HTTPException(404, "flow not found")
    if x.status not in {"draft", "paused"}:
        raise HTTPException(409, "pause flow before editing")
    before = _public(x)
    for key, value in req.model_dump().items(): setattr(x, key, value)
    _audit(db, auth, action="marketing.flow.updated",
           entity_type="marketing_flow", entity_id=x.id, before=before,
           after=_public(x))
    await db.commit(); await db.refresh(x); return _public(x)

@router.delete("/flows/{flow_id}")
async def delete_flow(flow_id: str, auth: AuthContext = Depends(admin),
                      db=Depends(db_dep)):
    x = await db.scalar(select(MarketingFlow).where(
        MarketingFlow.id == flow_id, MarketingFlow.tenant_id == auth.tenant_id))
    if not x:
        raise HTTPException(404, "flow not found")
    if x.status not in {"draft", "paused"}:
        raise HTTPException(409, "pause flow before deleting")
    if await db.scalar(select(FlowEnrollment.id).where(
            FlowEnrollment.tenant_id == auth.tenant_id,
            FlowEnrollment.flow_id == flow_id).limit(1)):
        raise HTTPException(409, "flow has enrollments")
    before = _public(x)
    await db.delete(x)
    _audit(db, auth, action="marketing.flow.deleted", entity_type="marketing_flow",
           entity_id=x.id, before=before, after={})
    await db.commit()
    return {"deleted": True}

@router.post("/flows/{flow_id}/transition")
async def flow_transition(flow_id: str, req: TransitionIn, auth: AuthContext = Depends(admin), db=Depends(db_dep)):
    status = {"activate": "active", "pause": "paused", "archive": "archived"}.get(req.action, req.action)
    _assert_state(status, FLOW_STATES); x = await db.scalar(select(MarketingFlow).where(MarketingFlow.id == flow_id, MarketingFlow.tenant_id == auth.tenant_id))
    if not x: raise HTTPException(404, "flow not found")
    if x.status == "archived" and status != x.status:
        raise HTTPException(409, "terminal flow")
    if req.action == "pause" and x.status != "active":
        raise HTTPException(409, "only active flows can be paused")
    if req.action == "archive" and x.status not in {"active", "paused", "archived"}:
        raise HTTPException(409, "only active or paused flows can be archived")
    if status == "active" and not x.steps:
        raise HTTPException(422, "active flow requires at least one step")
    before = _public(x)
    x.status = status
    affected = 0
    if status == "paused":
        result = await db.execute(update(FlowEnrollment).where(
            FlowEnrollment.tenant_id == auth.tenant_id,
            FlowEnrollment.flow_id == flow_id,
            FlowEnrollment.status == "active").values(status="paused"))
        affected = int(result.rowcount or 0)
    elif status == "active":
        result = await db.execute(update(FlowEnrollment).where(
            FlowEnrollment.tenant_id == auth.tenant_id,
            FlowEnrollment.flow_id == flow_id,
            FlowEnrollment.status == "paused").values(status="active"))
        affected = int(result.rowcount or 0)
    elif status == "archived":
        result = await db.execute(update(FlowEnrollment).where(
            FlowEnrollment.tenant_id == auth.tenant_id,
            FlowEnrollment.flow_id == flow_id,
            FlowEnrollment.status.in_(("active", "paused"))).values(
                status="cancelled", last_error="flow archived"))
        affected = int(result.rowcount or 0)
    _audit(db, auth, action="marketing.flow.transitioned",
           entity_type="marketing_flow", entity_id=x.id, before=before,
           after=_public(x), metadata={"requested_action": req.action,
                                       "affected_enrollments": affected})
    await db.commit()
    return _public(x)

@router.post("/events")
async def events(req: EventIn, auth: AuthContext = Depends(admin), db=Depends(db_dep)):
    try:
        x, created = await ingest_event(db, auth.tenant_id, req.model_dump())
    except ValueError as exc:
        if "event_key already used" in str(exc):
            raise HTTPException(409, str(exc)) from exc
        raise HTTPException(422, str(exc)) from exc
    return {"event": _public(x), "created": created}


async def _handle_provider_feedback(req: ProviderFeedbackIn, *, tenant_id: str,
                                    auth: AuthContext, db):
    """Shared admin/internal handler; tenant never comes from public input."""
    try:
        delivery, created, replay_reason = await apply_provider_feedback(
            db, tenant_id, req.model_dump())
    except ValueError as exc:
        message = str(exc)
        if message in {"delivery not found", "contact not found"}:
            raise HTTPException(404, message) from exc
        if "already used" in message or "replay" in message:
            raise HTTPException(409, message) from exc
        raise HTTPException(422, message) from exc
    if created:
        _audit(
            db, auth, action="marketing.provider_feedback.received",
            entity_type="marketing_delivery", entity_id=delivery.id,
            before={}, after=_public(delivery), metadata={
                "feedback_type": req.feedback_type,
                "provider": req.provider,
                "provider_receipt": req.provider_receipt,
                "event_key": req.event_key,
                "tenant_id": tenant_id,
            })
        try:
            await db.commit()
        except IntegrityError:
            # A simultaneous callback won one of the receipt unique
            # constraints. The receipt table is authoritative: only an
            # exact payload match is a replay; every key collision otherwise
            # remains a 409.
            await db.rollback()
            existing = await db.scalar(select(MarketingProviderFeedbackReceipt).where(
                MarketingProviderFeedbackReceipt.tenant_id == tenant_id,
                MarketingProviderFeedbackReceipt.event_key == req.event_key))
            if existing is None:
                existing = await db.scalar(select(MarketingProviderFeedbackReceipt).where(
                    MarketingProviderFeedbackReceipt.tenant_id == tenant_id,
                    MarketingProviderFeedbackReceipt.provider == req.provider,
                    MarketingProviderFeedbackReceipt.provider_receipt == req.provider_receipt))
            if existing is None:
                legacy = await db.scalar(select(MarketingEvent).where(
                    MarketingEvent.tenant_id == tenant_id,
                    MarketingEvent.event_key == req.event_key))
                if legacy is not None:
                    raise HTTPException(409, "event_key conflict")
                raise
            matches_request = (
                existing.event_key == req.event_key
                and existing.delivery_id == req.delivery_id
                and existing.contact_id == req.contact_id
                and existing.channel == req.channel
                and existing.provider == req.provider
                and existing.provider_receipt == req.provider_receipt
                and existing.feedback_type == req.feedback_type
                and dict(existing.details or {}) == dict(req.details or {})
                and existing.occurred_at_supplied == (req.occurred_at is not None)
                and (req.occurred_at is None
                     or existing.occurred_at == req.occurred_at)
            )
            if not matches_request:
                raise HTTPException(409, "provider feedback receipt conflict")
            delivery = await db.scalar(select(MarketingDelivery).where(
                MarketingDelivery.tenant_id == tenant_id,
                MarketingDelivery.id == req.delivery_id))
            if delivery is None:
                raise HTTPException(404, "delivery not found")
            if (delivery.contact_id != req.contact_id
                    or delivery.channel != req.channel
                    or delivery.action != "send"):
                raise HTTPException(409, "delivery ownership conflict")
            created, replay_reason = False, "event_key_replay"
    return {"delivery": _public(delivery), "created": created,
            "replayed": not created, "replay_reason": replay_reason}


@router.post("/provider-feedback")
async def provider_feedback(req: ProviderFeedbackIn,
                            auth: AuthContext = Depends(admin),
                            db=Depends(db_dep)):
    """Admin-authenticated normalized provider feedback ingress."""
    return await _handle_provider_feedback(
        req, tenant_id=auth.tenant_id, auth=auth, db=db)

class ConsentIn(BaseModel):
    channel: Literal["email", "whatsapp", "line"] = "email"
    status: str
    source: str = Field(default="api", max_length=80)

@router.get("/contacts/{contact_id}/consent")
async def get_consent(contact_id: str, auth: AuthContext = Depends(get_auth), db=Depends(db_dep)):
    rows = (await db.scalars(select(MarketingConsent).join(
        CrmContact,
        (CrmContact.id == MarketingConsent.contact_id)
        & (CrmContact.tenant_id == MarketingConsent.tenant_id),
    ).where(
        MarketingConsent.tenant_id == auth.tenant_id,
        MarketingConsent.contact_id == contact_id,
        CrmContact.archived_at.is_(None),
        CrmContact.merged_into_id.is_(None)))).all()
    feedback_rows = (await db.scalars(select(MarketingEvent).where(
        MarketingEvent.tenant_id == auth.tenant_id,
        MarketingEvent.contact_id == contact_id,
        MarketingEvent.event_type == "provider_feedback",
    ).order_by(MarketingEvent.occurred_at.desc(),
               MarketingEvent.id.desc()))).all()
    feedback_by_channel = {}
    for event in feedback_rows:
        props = event.properties if isinstance(event.properties, dict) else {}
        feedback_by_channel.setdefault(str(props.get("channel") or ""), props)
    result = []
    for consent in rows:
        item = _public(consent)
        feedback = feedback_by_channel.get(consent.channel)
        if feedback:
            item["provider_feedback"] = feedback
            if consent.status == "suppressed":
                item["suppression_reason"] = (
                    "provider_hard_bounce" if feedback.get("feedback_type") == "hard_bounce"
                    else "provider_complaint" if feedback.get("feedback_type") == "complaint"
                    else (consent.source if str(consent.source or "").startswith("provider:") else ""))
        elif consent.status == "suppressed" and str(consent.source or "").startswith("provider:"):
            item["suppression_reason"] = consent.source
        result.append(item)
    return {"consents": result}

@router.put("/contacts/{contact_id}/consent")
async def put_consent(contact_id: str, req: ConsentIn, auth: AuthContext = Depends(admin), db=Depends(db_dep)):
    if req.status not in {"subscribed", "unsubscribed", "suppressed"}: raise HTTPException(422, "invalid consent status")
    if not await db.scalar(select(CrmContact.id).where(
            CrmContact.tenant_id == auth.tenant_id,
            CrmContact.id == contact_id,
            CrmContact.archived_at.is_(None),
            CrmContact.merged_into_id.is_(None)).with_for_update()):
        raise HTTPException(404, "contact not found")
    # The contact lock above is the common serialization boundary with CRM
    # merge and the internal consent writer.  Lock the existing unique row as
    # well so concurrent updates cannot lose writes.
    x = await db.scalar(select(MarketingConsent).where(MarketingConsent.tenant_id == auth.tenant_id, MarketingConsent.contact_id == contact_id, MarketingConsent.channel == req.channel).with_for_update())
    before = _public(x) if x else {}
    if not x: x = MarketingConsent(id=uid(), tenant_id=auth.tenant_id, contact_id=contact_id, channel=req.channel); db.add(x)
    x.status, x.source, x.changed_at = req.status, req.source, datetime.utcnow()
    db.add(MarketingConsentHistory(tenant_id=auth.tenant_id, contact_id=contact_id, channel=req.channel, status=req.status, source=req.source, changed_at=x.changed_at))
    await db.flush()
    _audit(db, auth, action="marketing.consent.updated",
           entity_type="marketing_consent", entity_id=x.id, before=before,
           after=_public(x))
    await db.commit(); await db.refresh(x); return _public(x)

@router.get("/contacts/{contact_id}/consent/history")
async def consent_history(contact_id: str,
                          page: int = Query(1, ge=1),
                          page_size: int = Query(50, ge=1, le=200),
                          auth: AuthContext = Depends(get_auth),
                          db=Depends(db_dep)):
    stmt = select(MarketingConsentHistory).join(
        CrmContact,
        (CrmContact.id == MarketingConsentHistory.contact_id)
        & (CrmContact.tenant_id == MarketingConsentHistory.tenant_id),
    ).where(
        MarketingConsentHistory.tenant_id == auth.tenant_id,
        MarketingConsentHistory.contact_id == contact_id,
        CrmContact.archived_at.is_(None),
        CrmContact.merged_into_id.is_(None))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(
        MarketingConsentHistory.changed_at.desc(),
        MarketingConsentHistory.id.desc()).offset(
            (page - 1) * page_size).limit(page_size))).all()
    return {"total": int(total or 0), "page": page,
            "page_size": page_size, "history": [_public(x) for x in rows]}

def _consent_center_query(tenant_id: str, channel: str, status: str,
                          search: str):
    stmt = select(MarketingConsent, CrmContact).join(
        CrmContact,
        (CrmContact.id == MarketingConsent.contact_id)
        & (CrmContact.tenant_id == MarketingConsent.tenant_id),
    ).where(MarketingConsent.tenant_id == tenant_id,
            CrmContact.archived_at.is_(None),
            CrmContact.merged_into_id.is_(None))
    if channel:
        stmt = stmt.where(MarketingConsent.channel == channel)
    if status:
        stmt = stmt.where(MarketingConsent.status == status)
    needle = (search or "").strip().lower()
    if needle:
        stmt = stmt.where(or_(
            func.lower(CrmContact.name).contains(needle),
            func.lower(CrmContact.email).contains(needle),
        ))
    return stmt

def _consent_center_row(consent: MarketingConsent, contact: CrmContact):
    return {**_public(consent), "contact_name": contact.name or "",
            "contact_email": contact.email or "",
            "contact": {"id": contact.id, "name": contact.name or "",
                        "email": contact.email or ""}}


async def _latest_provider_feedback(db, tenant_id: str,
                                    contact_ids: set[str]) -> dict:
    """Return latest feedback properties keyed by (contact, channel)."""
    if not contact_ids:
        return {}
    rows = (await db.scalars(select(MarketingEvent).where(
        MarketingEvent.tenant_id == tenant_id,
        MarketingEvent.contact_id.in_(contact_ids),
        MarketingEvent.event_type == "provider_feedback",
    ).order_by(MarketingEvent.occurred_at.desc(),
               MarketingEvent.id.desc()))).all()
    result = {}
    for event in rows:
        props = event.properties if isinstance(event.properties, dict) else {}
        key = (event.contact_id, str(props.get("channel") or ""))
        result.setdefault(key, props)
    return result

def _csv_safe(value: object) -> str:
    """Prevent spreadsheet formula execution for exported user-controlled text."""
    text = "" if value is None else str(value)
    return f"'{text}" if text.startswith(("=", "+", "-", "@")) else text

@router.get("/consents")
async def consent_center(
    channel: str = Query(""), status: str = Query(""),
    search: str = Query(""), page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    auth: AuthContext = Depends(get_auth), db=Depends(db_dep),
):
    stmt = _consent_center_query(auth.tenant_id, channel, status, search)
    total = await db.scalar(select(func.count()).select_from(
        stmt.with_only_columns(MarketingConsent.id).order_by(None).subquery()))
    rows = (await db.execute(stmt.order_by(
        MarketingConsent.changed_at.desc()).offset(
            (page - 1) * page_size).limit(page_size))).all()
    feedback = await _latest_provider_feedback(
        db, auth.tenant_id, {consent.contact_id for consent, _ in rows})
    public_rows = []
    for consent, contact in rows:
        item = _consent_center_row(consent, contact)
        provider_feedback = feedback.get((consent.contact_id, consent.channel))
        if provider_feedback:
            item["provider_feedback"] = provider_feedback
            if consent.status == "suppressed":
                item["suppression_reason"] = (
                    "provider_hard_bounce" if provider_feedback.get("feedback_type") == "hard_bounce"
                    else "provider_complaint" if provider_feedback.get("feedback_type") == "complaint"
                    else (consent.source if str(consent.source or "").startswith("provider:") else ""))
        elif consent.status == "suppressed" and str(consent.source or "").startswith("provider:"):
            item["suppression_reason"] = consent.source
        public_rows.append(item)
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "consents": public_rows}

@router.get("/consents/export")
async def export_consent_center(
    channel: str = Query(""), status: str = Query(""),
    search: str = Query(""),
    auth: AuthContext = Depends(get_auth), db=Depends(db_dep),
):
    stmt = _consent_center_query(auth.tenant_id, channel, status, search)
    rows = (await db.execute(stmt.order_by(
        MarketingConsent.changed_at.desc()).limit(10_000))).all()
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(["id", "contact_id", "name", "email", "channel",
                     "status", "source", "changed_at"])
    for consent, contact in rows:
        writer.writerow([_csv_safe(consent.id), _csv_safe(contact.id),
                         _csv_safe(contact.name or ""),
                         _csv_safe(contact.email or ""),
                         _csv_safe(consent.channel),
                         _csv_safe(consent.status),
                         _csv_safe(consent.source or ""),
                         _csv_safe(consent.changed_at.isoformat())
                         if consent.changed_at else ""])
    return Response(content="\ufeff" + output.getvalue(),
                    media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition":
                             "attachment; filename=marketing_consents.csv"})

@router.get("/flows/{flow_id}/enrollments")
async def flow_enrollments(flow_id: str,
                           page: int = Query(1, ge=1),
                           page_size: int = Query(100, ge=1, le=200),
                           auth: AuthContext = Depends(get_auth),
                           db=Depends(db_dep)):
    if not await db.scalar(select(MarketingFlow.id).where(
            MarketingFlow.tenant_id == auth.tenant_id,
            MarketingFlow.id == flow_id)):
        raise HTTPException(404, "flow not found")
    stmt = select(FlowEnrollment).where(
        FlowEnrollment.tenant_id == auth.tenant_id,
        FlowEnrollment.flow_id == flow_id)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(
        FlowEnrollment.updated_at.desc(), FlowEnrollment.id.asc()).offset(
            (page - 1) * page_size).limit(page_size))).all()
    enrollment_ids = [row.id for row in rows]
    latest_deliveries = {}
    if enrollment_ids:
        delivery_rows = (await db.scalars(select(MarketingDelivery).where(
            MarketingDelivery.tenant_id == auth.tenant_id,
            MarketingDelivery.flow_id == flow_id,
            MarketingDelivery.enrollment_id.in_(enrollment_ids),
        ).order_by(MarketingDelivery.created_at.desc(),
                   MarketingDelivery.id.desc()))).all()
        for delivery in delivery_rows:
            latest_deliveries.setdefault(delivery.enrollment_id, delivery)
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "enrollments": [{**_public(row), "latest_delivery": (
                _public(delivery) if (
                    delivery := latest_deliveries.get(row.id)) else None)}
                for row in rows]}

@router.post("/enrollments/{enrollment_id}/retry")
async def retry_enrollment(enrollment_id: str, auth: AuthContext = Depends(admin), db=Depends(db_dep)):
    x = await db.scalar(select(FlowEnrollment).where(FlowEnrollment.id == enrollment_id, FlowEnrollment.tenant_id == auth.tenant_id))
    if not x: raise HTTPException(404, "enrollment not found")
    if x.status not in {"failed", "paused"}: raise HTTPException(409, "enrollment is not retryable")
    if not await db.scalar(select(MarketingFlow.id).where(
            MarketingFlow.tenant_id == auth.tenant_id,
            MarketingFlow.id == x.flow_id,
            MarketingFlow.status == "active")):
        raise HTTPException(409, "activate flow before retrying enrollment")
    before = _public(x)
    x.status, x.next_run_at, x.last_error = "active", datetime.utcnow(), ""
    x.attempts, x.failed_at, x.last_attempt_at = 0, None, None
    _audit(db, auth, action="marketing.enrollment.retried",
           entity_type="marketing_flow_enrollment", entity_id=x.id,
           before=before, after=_public(x))
    await db.commit()
    return _public(x)

@router.get("/trends")
async def trends(campaign_id: str = "", days: int = Query(30, ge=1, le=365),
                 auth: AuthContext = Depends(get_auth), db=Depends(db_dep)):
    cutoff = datetime.utcnow() - timedelta(days=days)
    bind = db.get_bind()
    if bind and bind.dialect.name == "postgresql":
        day_expr = func.date_trunc("day", MarketingEvent.occurred_at)
    else:
        day_expr = func.date(MarketingEvent.occurred_at)
    revenue_value = MarketingEvent.properties["revenue_cents"].as_integer()
    revenue_expr = func.coalesce(func.sum(case(
        (MarketingEvent.event_type.in_(("conversion", "payment_success")),
         revenue_value), else_=0)), 0)
    q = select(
        day_expr.label("day"),
        MarketingEvent.event_type.label("event_type"),
        func.count(MarketingEvent.id).label("event_count"),
        revenue_expr.label("revenue_cents"),
    ).where(
        MarketingEvent.tenant_id == auth.tenant_id,
        MarketingEvent.occurred_at >= cutoff)
    if campaign_id:
        q = q.where(MarketingEvent.campaign_id == campaign_id)
    q = q.group_by(day_expr, MarketingEvent.event_type).order_by(day_expr)
    rows = (await db.execute(q)).all()
    result = {}
    for row in rows:
        day_value = row.day
        day = day_value.isoformat()[:10] if hasattr(day_value, "isoformat") else str(day_value)[:10]
        bucket = result.setdefault(day, {"sent": 0, "delivered": 0,
            "open": 0, "click": 0, "conversion": 0, "revenue_cents": 0})
        bucket[row.event_type] = bucket.get(row.event_type, 0) + int(
            row.event_count or 0)
        bucket["revenue_cents"] += int(row.revenue_cents or 0)
    return {"trend": [{"date": k, **v} for k, v in sorted(result.items())]}

@router.post("/tick")
async def tick(auth: AuthContext = Depends(admin), db=Depends(db_dep)):
    campaigns = await advance_campaigns(db, auth.tenant_id)
    rows = await run_tick(db, auth.tenant_id); return {"processed": len(rows), "campaigns_advanced": campaigns, "delivery_status": "provider_outbox_or_suppressed", "deliveries": [_public(x) for x in rows]}

@internal_router.post("/events", dependencies=[Depends(verify_internal)])
async def internal_event(req: InternalEventIn, db=Depends(db_dep)):
    payload = req.model_dump(exclude={"tenant_id", "email", "name"})
    contact = None
    if payload.get("contact_id"):
        contact = await db.scalar(select(CrmContact).where(
            CrmContact.tenant_id == req.tenant_id,
            CrmContact.id == payload["contact_id"],
            CrmContact.archived_at.is_(None),
            CrmContact.merged_into_id.is_(None)).with_for_update())
    if contact is None:
        contact = await _resolve_marketing_contact(
            db, tenant_id=req.tenant_id, email=req.email, name=req.name,
            is_customer=payload.get("event_type") in {
                "payment_success", "order_paid", "post_purchase"})
    if contact:
        payload["contact_id"] = contact.id
    if not payload.get("campaign_id"):
        utm_campaign = str((payload.get("properties") or {}).get(
            "utm_campaign") or "").strip()
        if utm_campaign:
            campaigns = (await db.scalars(select(MarketingCampaign).where(
                MarketingCampaign.tenant_id == req.tenant_id))).all()
            campaign = next((row for row in campaigns if utm_campaign in {
                row.id, row.name,
                str((row.utm or {}).get("utm_campaign") or "")}), None)
            if campaign:
                payload["campaign_id"] = campaign.id
    try:
        event, created = await ingest_event(db, req.tenant_id, payload)
    except ValueError as exc:
        if "event_key already used" in str(exc):
            raise HTTPException(409, str(exc)) from exc
        raise HTTPException(422, str(exc)) from exc
    return {"event": _public(event), "created": created}

@internal_router.put("/email-consent", dependencies=[Depends(verify_internal)])
async def internal_email_consent(req: InternalEmailConsentIn, db=Depends(db_dep)):
    if req.status not in {"subscribed", "unsubscribed", "suppressed"}:
        raise HTTPException(422, "invalid consent status")
    # Resolve and lock the active, unmerged identity before touching consent.
    # First-touch Newsletter and unsubscribe calls may create their CRM
    # marketing identity; deterministic IDs make concurrent creates converge.
    contact = await _resolve_marketing_contact(
        db, tenant_id=req.tenant_id, email=req.email)
    if not contact:
        raise HTTPException(422, "active contact not found")
    consent = await db.scalar(select(MarketingConsent).where(
        MarketingConsent.tenant_id == req.tenant_id,
        MarketingConsent.contact_id == contact.id,
        MarketingConsent.channel == "email").with_for_update())
    before = _public(consent) if consent else {}
    if not consent:
        consent = MarketingConsent(
            tenant_id=req.tenant_id, contact_id=contact.id, channel="email")
        db.add(consent)
    consent.status = req.status
    consent.source = req.source
    consent.changed_at = datetime.utcnow()
    db.add(MarketingConsentHistory(
        tenant_id=req.tenant_id, contact_id=contact.id, channel="email",
        status=req.status, source=req.source, changed_at=consent.changed_at))
    await db.flush()
    _audit(db, AuthContext(user_id="internal", tenant_id=req.tenant_id,
                           role="admin", actor_kind="system"),
           action="marketing.consent.updated",
           entity_type="marketing_consent", entity_id=consent.id,
           before=before, after=_public(consent),
           metadata={"source": "internal"})
    await db.commit()
    return {"contact_id": contact.id, "status": consent.status}


@internal_router.post("/provider-feedback", dependencies=[Depends(verify_internal)])
async def internal_provider_feedback(req: InternalProviderFeedbackIn,
                                     db=Depends(db_dep)):
    """Internal provider callback ingress, authenticated by X-Internal-Token."""
    auth = AuthContext(user_id="internal", tenant_id=req.tenant_id,
                       role="admin", actor_kind="system")
    return await _handle_provider_feedback(
        req, tenant_id=req.tenant_id, auth=auth, db=db)


# Keep the descriptive delivery-feedback alias for existing provider
# adapters while exposing one canonical provider-feedback contract.
internal_router.add_api_route(
    "/delivery-feedback", internal_provider_feedback, methods=["POST"],
    dependencies=[Depends(verify_internal)])
