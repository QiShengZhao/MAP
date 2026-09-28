"""Tenant-scoped internal RPC for the ERP-owned event outbox."""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from MAPstore.core.config import settings
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ERP
from MAPstore.backend.domain.erp_models import ErpAuditEvent
from MAPstore.services.shop_erp.connector_api import (
    OutcomeConnectorGrant, authorize_outcome_connector)
from MAPstore.services.shop_erp.events import (
    dead_letter_events, enqueue_event, enqueue_price_changed, replay_event,
)


router = APIRouter(prefix="/internal/erp/events", tags=["internal-erp-events"])
get_db_erp = get_db_for(ERP)


def verify_internal(request: Request,
                    x_internal_token: str = Header(default="")) -> None:
    from MAPstore.core.service_credentials import require_commerce_service_request
    require_commerce_service_request(request, x_internal_token)


class PriceChangedIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=36)
    product_id: str = Field(min_length=1, max_length=64)
    variant_id: str = Field(default="", max_length=64)
    old_cents: int = Field(ge=0)
    new_cents: int = Field(ge=0)
    currency: str = Field(default="", max_length=8)
    source: str = Field(default="", max_length=64)


class ReplayIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=36)


class AuditWriteIn(BaseModel):
    """Trusted Platform-to-ERP audit DTO; it deliberately contains no ORM row."""
    tenant_id: str = Field(min_length=1, max_length=36)
    actor_id: str = Field(default="", max_length=36)
    actor_kind: str = Field(default="user", max_length=16)
    action: str = Field(min_length=1, max_length=64)
    entity_type: str = Field(default="", max_length=64)
    entity_id: str = Field(default="", max_length=64)
    before: dict = Field(default_factory=dict)
    after: dict = Field(default_factory=dict)
    metadata: dict = Field(default_factory=dict)


class DecisionSettledPayload(BaseModel):
    """Exact frozen H2 event contract plus the documented debug fields."""
    model_config = ConfigDict(extra="forbid")
    decision_id: str = Field(min_length=1, max_length=36)
    window: str = Field(min_length=1, max_length=16)
    verdict: Literal["hit", "miss", "inconclusive", "confounded"]
    observed_delta: float | None
    baseline_value: float | None
    feeds_rsi: bool
    env: Literal["sim", "prod"]
    tenant_id: str = Field(min_length=1, max_length=36)
    domain: str = Field(max_length=32)
    playbook_id: str = Field(max_length=128)
    observed_signal: str = Field(max_length=128)
    confounded_reason: str = Field(max_length=64)
    # 4F outcome/Metric Registry explanation fields. Defaults preserve the
    # frozen payloads emitted before correlation metadata existed.
    correlation_version: int = Field(default=0, ge=0, le=1)
    metric_name: str = Field(default="", max_length=64)
    metric_version: int = Field(default=0, ge=0)
    source_signal_id: str = Field(default="", max_length=36)
    settled_at: datetime

    @model_validator(mode="after")
    def validate_correlation_shape(self):
        if self.correlation_version == 0 and (
                self.metric_name or self.metric_version or self.source_signal_id):
            raise ValueError("correlation fields require correlation_version=1")
        if self.correlation_version == 1 and (
                not self.metric_name or self.metric_version < 1):
            raise ValueError("versioned correlation requires metric identity")
        return self


class DecisionSettledIn(BaseModel):
    """Frozen Agent outcome DTO accepted by the ERP event authority."""
    model_config = ConfigDict(extra="forbid")
    tenant_id: str = Field(min_length=1, max_length=36)
    decision_id: str = Field(min_length=1, max_length=36)
    idempotency_key: str = Field(min_length=1, max_length=255)
    payload: DecisionSettledPayload


def _event_dto(event) -> dict:
    return {
        "id": event.id,
        "tenant_id": event.tenant_id,
        "type": event.event_type,
        "aggregate_type": event.aggregate_type,
        "aggregate_id": event.aggregate_id,
        "attempts": event.attempts,
        "last_error": event.last_error or "",
        "trace_id": getattr(event, "trace_id", "") or "",
        "created_at": event.created_at.isoformat() if event.created_at else "",
    }


@router.get("/audit", dependencies=[Depends(verify_internal)])
async def list_audit(tenant_id: str = "", actor_kind: str = "",
                     limit: int = Query(200, ge=1, le=500),
                     db=Depends(get_db_erp)):
    """Cross-tenant ERP audit DTOs for the platform-admin facade."""
    stmt = select(ErpAuditEvent)
    if tenant_id:
        stmt = stmt.where(ErpAuditEvent.tenant_id == tenant_id)
    if actor_kind:
        stmt = stmt.where(ErpAuditEvent.actor_kind == actor_kind)
    rows = (await db.scalars(stmt.order_by(ErpAuditEvent.created_at.desc())
                             .limit(limit))).all()
    return {"events": [{
        "id": row.id,
        "tenant_id": row.tenant_id,
        "actor_id": row.actor_id,
        "actor_kind": getattr(row, "actor_kind", "user"),
        "action": row.action,
        "entity_type": row.entity_type,
        "entity_id": row.entity_id,
        "before_json": row.before_json,
        "after_json": row.after_json,
        "metadata_json": row.metadata_json,
        "created_at": row.created_at.isoformat(),
    } for row in rows]}


@router.post("/audit", dependencies=[Depends(verify_internal)])
async def write_audit(req: AuditWriteIn, db=Depends(get_db_erp)):
    """Write a Platform-originated audit record in the ERP authority.

    This keeps the Platform process DTO-only: it never imports ERP ORM models
    or writes through a Platform-bound session.
    """
    row = ErpAuditEvent(
        tenant_id=req.tenant_id, actor_id=req.actor_id,
        actor_kind=req.actor_kind, action=req.action,
        entity_type=req.entity_type, entity_id=req.entity_id,
        before_json=req.before, after_json=req.after,
        metadata_json=req.metadata)
    db.add(row)
    await db.commit()
    return {"id": row.id}


@router.get("/dead", dependencies=[Depends(verify_internal)])
async def list_dead(tenant_id: str = Query(..., min_length=1),
                    limit: int = Query(100, ge=1, le=500),
                    db=Depends(get_db_erp)):
    rows = await dead_letter_events(db, tenant_id=tenant_id, limit=limit)
    return {"events": [_event_dto(row) for row in rows]}


@router.post("/dead/{event_id}/replay",
             dependencies=[Depends(verify_internal)])
async def replay_dead(event_id: str, req: ReplayIn, db=Depends(get_db_erp)):
    ok = await replay_event(db, event_id, tenant_id=req.tenant_id)
    if not ok:
        raise HTTPException(404, "dead-letter event not found")
    await db.commit()
    return {"replayed": True, "event_id": event_id}


@router.post("/price-changed", dependencies=[Depends(verify_internal)])
async def price_changed(req: PriceChangedIn, db=Depends(get_db_erp)):
    await enqueue_price_changed(
        db, tenant_id=req.tenant_id, product_id=req.product_id,
        variant_id=req.variant_id, old_cents=req.old_cents,
        new_cents=req.new_cents, currency=req.currency, source=req.source)
    await db.commit()
    return {"enqueued": req.old_cents != req.new_cents}


@router.post("/decision-settled")
async def decision_settled(req: DecisionSettledIn, request: Request,
                          grant: OutcomeConnectorGrant = Depends(authorize_outcome_connector),
                          db=Depends(get_db_erp)):
    """Idempotently materialize a Platform outcome in the ERP outbox.

    Scope fields are checked twice (request envelope and frozen payload) so a
    malformed trusted-service call cannot publish one tenant's fact under
    another tenant or aggregate.
    """
    payload = req.payload.model_dump(mode="json")
    if payload.get("tenant_id") != req.tenant_id:
        raise HTTPException(422, "payload tenant_id does not match envelope")
    if payload.get("decision_id") != req.decision_id:
        raise HTTPException(422, "payload decision_id does not match envelope")
    if req.tenant_id != grant.tenant_id or payload.get("env") != grant.env:
        raise HTTPException(422, "outcome payload does not match connector scope")
    expected_key = f"decision.settled:{req.decision_id}:{payload.get('window', '')}"
    if req.idempotency_key != expected_key or request.headers["Idempotency-Key"] != req.idempotency_key:
        raise HTTPException(422, "invalid decision.settled idempotency key")
    # Persist the authenticated app scope without changing the frozen H2 fields.
    # A replay cannot reuse the tenant/key under a new grant/application.
    payload["outcome_provenance"] = grant.model_dump(exclude={"secret_ref"})
    event = await enqueue_event(
        db, tenant_id=req.tenant_id, event_type="decision.settled",
        idempotency_key=req.idempotency_key,
        aggregate_type="agent_decision", aggregate_id=req.decision_id,
        payload=payload)
    if (event is None or event.event_type != "decision.settled"
            or event.aggregate_type != "agent_decision" or event.aggregate_id != req.decision_id
            or event.payload != payload):
        await db.rollback()
        raise HTTPException(409, "idempotency key already belongs to a different outcome")
    await db.commit()
    return {"enqueued": True, "event_id": event.id if event else ""}
