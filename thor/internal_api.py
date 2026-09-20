"""Private persistence API owned by the Agent service."""

from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from thor.domain.models import AgentDecision
from thor_platform.config import settings
from thor_platform.db import get_db

router = APIRouter(prefix="/internal/agent", tags=["agent-internal"])


def verify_internal(x_internal_token: str = Header(...)) -> None:
    if x_internal_token != settings.INTERNAL_TOKEN:
        raise HTTPException(403, "forbidden")


class DecisionIn(BaseModel):
    payload: dict


@router.post("/decisions", dependencies=[Depends(verify_internal)])
async def record_decision(req: DecisionIn, db=Depends(get_db)):
    payload = dict(req.payload)
    # JSON RPC transports timestamps as ISO-8601 strings, while SQLAlchemy's
    # DateTime columns require datetime objects (SQLite enforces this too).
    # Parse only the model's temporal fields and reject malformed authority
    # input instead of persisting ambiguous strings.
    for field in ("created_at", "decided_at", "acted_at"):
        value = payload.get(field)
        if value is None or isinstance(value, datetime):
            continue
        if not isinstance(value, str):
            raise HTTPException(422, f"{field} must be an ISO-8601 timestamp")
        try:
            payload[field] = datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise HTTPException(
                422, f"{field} must be an ISO-8601 timestamp") from exc
    row = AgentDecision(**payload)
    db.add(row)
    await db.commit()
    return {"id": row.id}


@router.get("/decision-context", dependencies=[Depends(verify_internal)])
async def decision_context(tenant_id: str, run_id: str, db=Depends(get_db)):
    decision = await db.scalar(select(AgentDecision).where(
        AgentDecision.tenant_id == tenant_id,
        AgentDecision.run_id == run_id,
    ).order_by(AgentDecision.created_at.desc()))
    if decision is None:
        return {"decision_id": "", "signals": {}}
    snapshot = decision.snapshot_json or {}
    signals = snapshot.get("signals")
    return {"decision_id": decision.id,
            "signals": signals if isinstance(signals, dict) else {}}
