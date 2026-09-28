"""Read-only event DTOs for the Thor Signals connector.

Commerce remains the authority for outbox state; this module exposes a narrow,
cursor-paged service contract and never returns ORM objects.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hmac
import json
import os
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import (AwareDatetime, BaseModel, ConfigDict, Field, StrictInt,
                      StrictStr, field_validator, model_validator)
from sqlalchemy import and_, or_, select

from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ERP

router = APIRouter(prefix="/internal/erp/events/signals", tags=["erp-connectors"])
get_db_erp = get_db_for(ERP)


def _event_dto(event: ErpOutboxEvent) -> dict:
    return {
        "id": event.id,
        "tenant_id": event.tenant_id,
        "event_type": event.event_type,
        "payload": dict(event.payload or {}),
        "created_at": event.created_at.isoformat() if event.created_at else None,
        "published_at": event.published_at.isoformat()
        if event.published_at else None,
    }


async def published_event_batch(
        db, *, after_published_at: datetime | None = None,
        after_id: str = "", limit: int = 500) -> dict:
    """Return a stable page of published events and an opaque continuation."""
    size = max(1, min(int(limit), 500))
    stmt = select(ErpOutboxEvent).where(
        ErpOutboxEvent.status == "published",
        ErpOutboxEvent.published_at.is_not(None),
    )
    if after_published_at is not None:
        stmt = stmt.where(or_(
            ErpOutboxEvent.published_at > after_published_at,
            and_(ErpOutboxEvent.published_at == after_published_at,
                 ErpOutboxEvent.id > after_id),
        ))
    rows = list((await db.scalars(stmt.order_by(
        ErpOutboxEvent.published_at, ErpOutboxEvent.id
    ).limit(size + 1))).all())
    has_more = len(rows) > size
    page = rows[:size]
    last = page[-1] if page else None
    return {
        "events": [_event_dto(event) for event in page],
        "has_more": has_more,
        "next_published_at": last.published_at.isoformat() if last else None,
        "next_id": last.id if last else "",
    }


# This owner implements its own wire schema. Thor consumes HTTP DTOs and never
# imports these classes, this ORM, Commerce settings, or Commerce credentials.
_Name = Annotated[StrictStr, Field(min_length=1, max_length=128,
                                  pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]*$")]
_EVENT_TYPES = ("order.refunded", "order.cancelled", "price.changed")


class SignalScope(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    tenant_id: _Name
    env: Literal["sim", "prod"]
    application_id: _Name
    schema_version: Literal[1]

    @field_validator("schema_version", mode="before")
    @classmethod
    def exact_schema(cls, value):
        if type(value) is not int or value != 1:
            raise ValueError("unsupported signal schema")
        return value


class SignalConnectorGrant(SignalScope):
    source_id: _Name
    secret_ref: StrictStr


class SignalObservationRequest(SignalScope):
    source_id: _Name
    after_published_at: AwareDatetime | None = None
    after_id: Annotated[StrictStr, Field(max_length=36)] = ""
    limit: Annotated[StrictInt, Field(ge=1, le=500)] = 500

    @model_validator(mode="after")
    def paired_cursor(self):
        if bool(self.after_published_at) != bool(self.after_id):
            raise ValueError("cursor requires both timestamp and event ID")
        return self


def _unique_json_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate configuration key")
        result[key] = value
    return result


def _single_header(request: Request, name: str, *, credentials=False) -> str:
    values = request.headers.getlist(name)
    if len(values) > 1:
        raise HTTPException(403, "duplicate connector header")
    if not values or not values[0]:
        raise HTTPException(401 if credentials else 403, "required connector header missing")
    return values[0]


def _authorize_connector(request: Request, *, outcome=False):
    """Fresh owner grant and dedicated opaque secret; never an internal/JWT gate."""
    connector_id = _single_header(request, "X-Connector-Id", credentials=True)
    token = _single_header(request, "X-Connector-Token", credentials=True)
    scope_headers = {field: _single_header(request, header) for header, field in (
        ("X-Tenant-Id", "tenant_id"), ("X-Environment", "env"),
        ("X-Application-Id", "application_id"))}
    schema = _single_header(request, "X-Connector-Schema")
    if outcome:
        _single_header(request, "Idempotency-Key")
    purpose = "OUTCOME" if outcome else "SIGNAL"
    try:
        raw = os.environ.get(f"COMMERCE_{purpose}_CONNECTORS", "")
        if not raw or len(raw) > 128 * 1024:
            raise ValueError
        grants = json.loads(raw, object_pairs_hook=_unique_json_object)
        if not isinstance(grants, dict):
            raise ValueError
        configured = grants.get(connector_id)
        if configured is None:
            raise HTTPException(403, "connector is not registered")
        cls = OutcomeConnectorGrant if outcome else SignalConnectorGrant
        grant = cls.model_validate(configured)
        reference = urlsplit(grant.secret_ref)
        if (reference.scheme != "env" or reference.path or reference.query or reference.fragment
                or not re.fullmatch(rf"COMMERCE_(?:{purpose}|CONNECTOR)_[A-Z0-9_]+", reference.netloc)
                or any(part in reference.netloc for part in ("INTERNAL_TOKEN", "JWT", "ACCESS_TOKEN", "AUTH_TOKEN"))):
            raise ValueError
        secret = os.environ.get(reference.netloc, "")
        from MAPstore.core.config import settings
        forbidden = (settings.INTERNAL_TOKEN, os.environ.get("INTERNAL_TOKEN", ""),
                     os.environ.get("COMMERCE_INTERNAL_TOKEN", ""),
                     os.environ.get("THOR_INTERNAL_TOKEN", ""))
        if (not 32 <= len(secret) <= 512 or any(ord(c) <= 32 for c in secret)
                or len(secret.split(".")) == 3 or secret in forbidden):
            raise ValueError
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(503, "connector authority unavailable") from None
    if len(token) > 512 or not hmac.compare_digest(secret.encode(), token.encode()):
        raise HTTPException(403, "connector authentication denied")
    if schema != "1" or any(value != getattr(grant, field) for field, value in scope_headers.items()):
        raise HTTPException(403, "connector header scope mismatch")
    request.state.tenant_id = grant.tenant_id
    request.state.commerce_service_context = True
    request.state.commerce_connector_scope = grant.model_dump(exclude={"secret_ref", "source_id"})
    return grant


def authorize_signal_connector(request: Request) -> SignalConnectorGrant:
    return _authorize_connector(request)


class OutcomeConnectorGrant(SignalScope):
    secret_ref: StrictStr


def authorize_outcome_connector(request: Request) -> OutcomeConnectorGrant:
    return _authorize_connector(request, outcome=True)


def _utc_naive(value: datetime) -> datetime:
    return value.astimezone(timezone.utc).replace(tzinfo=None) if value.tzinfo else value


def _wire_time(value: datetime) -> str:
    return _utc_naive(value).replace(tzinfo=timezone.utc).isoformat()


def _observation_payload(kind: str, payload: dict) -> dict:
    key = "product_id" if kind == "price.changed" else "order_id"
    identity = payload.get(key)
    if (not isinstance(identity, str) or not 1 <= len(identity) <= 64
            or any(ord(c) < 32 for c in identity)):
        raise ValueError("invalid observation entity")
    result = {key: identity}
    if kind == "order.refunded":
        cents = payload.get("refunded_cents")
        if type(cents) is not int or not 0 <= cents <= 2**53 - 1:
            raise ValueError("invalid cumulative refund observation")
        result["refunded_cents"] = cents
    return result


async def observation_batch(db, request: SignalObservationRequest,
                            grant: SignalConnectorGrant) -> dict:
    """Owner read with provenance checks and bounded stable publication paging.

    Unstamped legacy events within the rolling window are unavailable evidence;
    they cannot silently disappear and produce a fabricated zero.
    """
    for field in ("tenant_id", "env", "application_id", "schema_version", "source_id"):
        if getattr(request, field) != getattr(grant, field):
            raise HTTPException(403, "signal connector application scope mismatch")
    from MAPstore.services.shop_erp.events import load_signal_provenance_mapper
    try:
        mapped = load_signal_provenance_mapper()(grant.tenant_id)
        if mapped != grant.model_dump(exclude={"secret_ref", "source_id"}):
            raise ValueError
    except (ValueError, TypeError):
        raise HTTPException(503, "signal source owner mapping unavailable") from None
    observed_at = datetime.now(timezone.utc).replace(tzinfo=None)
    provenance = ErpOutboxEvent.payload["signal_provenance"]
    prov_tenant = provenance["tenant_id"].as_string()
    prov_env = provenance["env"].as_string()
    prov_app = provenance["application_id"].as_string()
    prov_schema = provenance["schema_version"].as_integer()
    base = select(ErpOutboxEvent).where(
        ErpOutboxEvent.tenant_id == grant.tenant_id,
        ErpOutboxEvent.status == "published", ErpOutboxEvent.published_at.is_not(None),
        ErpOutboxEvent.published_at <= observed_at,
        ErpOutboxEvent.event_type.in_(_EVENT_TYPES))
    # Check readiness before reporting even an empty page. No provenance is
    # inferred from settings or the requesting deployment's environment.
    malformed = await db.scalar(base.where(
        ErpOutboxEvent.created_at >= observed_at - timedelta(days=7),
        or_(prov_tenant.is_(None), prov_tenant != ErpOutboxEvent.tenant_id,
            prov_env.is_(None), prov_env.not_in(("sim", "prod")),
            prov_app.is_(None), prov_app == "", prov_schema.is_(None), prov_schema != 1)).limit(1))
    if malformed is not None:
        raise HTTPException(503, "signal source provenance unavailable")
    stmt = base.where(prov_tenant == grant.tenant_id, prov_env == grant.env,
                      prov_app == grant.application_id)
    if request.after_published_at is not None:
        cursor = _utc_naive(request.after_published_at)
        if cursor > observed_at:
            raise HTTPException(422, "signal cursor is in the future")
        stmt = stmt.where(or_(ErpOutboxEvent.published_at > cursor,
            and_(ErpOutboxEvent.published_at == cursor, ErpOutboxEvent.id > request.after_id)))
    rows = list((await db.scalars(stmt.order_by(ErpOutboxEvent.published_at, ErpOutboxEvent.id)
                                  .limit(request.limit + 1))).all())
    page = rows[:request.limit]
    events = []
    try:
        for row in page:
            checked = SignalScope.model_validate((row.payload or {}).get("signal_provenance"))
            if any(getattr(checked, field) != getattr(grant, field)
                   for field in ("tenant_id", "env", "application_id")):
                raise ValueError
            if (row.created_at is None or _utc_naive(row.created_at) > _utc_naive(row.published_at)
                    or not row.id or len(row.id) > 36):
                raise ValueError
            events.append({**checked.model_dump(), "id": row.id, "event_type": row.event_type,
                "occurred_at": _wire_time(row.created_at), "published_at": _wire_time(row.published_at),
                "payload": _observation_payload(row.event_type, row.payload)})
    except (ValueError, TypeError):
        raise HTTPException(503, "signal source observation invalid") from None
    last = page[-1] if page else None
    return {**{field: getattr(grant, field) for field in
               ("tenant_id", "env", "application_id", "source_id", "schema_version")},
            "observed_at": _wire_time(observed_at), "events": events,
            "has_more": len(rows) > request.limit,
            "next_published_at": _wire_time(last.published_at) if last else
                (_wire_time(request.after_published_at) if request.after_published_at else None),
            "next_id": last.id if last else request.after_id}


@router.post("/observations/v1")
async def registered_signal_observations(
        req: SignalObservationRequest,
        grant: SignalConnectorGrant = Depends(authorize_signal_connector),
        db=Depends(get_db_erp)):
    return await observation_batch(db, req, grant)


class PublishedEventsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    after_published_at: datetime | None = None
    after_id: str = Field(default="", max_length=36)
    limit: Annotated[StrictInt, Field(ge=1, le=500)] = 500


def _verify_commerce_rpc(request: Request, x_internal_token: str = Header(default="")):
    from MAPstore.core.service_credentials import require_commerce_service_request
    require_commerce_service_request(request, x_internal_token)


@router.post("/published-events", dependencies=[Depends(_verify_commerce_rpc)])
async def legacy_published_events(req: PublishedEventsRequest, db=Depends(get_db_erp)):
    """Intra-Commerce compatibility DTO; Catalog never opens an ERP session."""
    return await published_event_batch(db, after_published_at=req.after_published_at,
                                       after_id=req.after_id, limit=req.limit)
