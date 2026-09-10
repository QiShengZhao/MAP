"""Private persistence API owned by the Agent service."""

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel
from sqlalchemy import select

from agent.domain.models import AgentDecision
from map_platform.config import settings
from map_platform.db import get_db

router = APIRouter(prefix="/internal/agent", tags=["agent-internal"])


def verify_internal(x_internal_token: str = Header(...)) -> None:
    if x_internal_token != settings.INTERNAL_TOKEN:
        raise HTTPException(403, "forbidden")


class DecisionIn(BaseModel):
    payload: dict


@router.post("/decisions", dependencies=[Depends(verify_internal)])
async def record_decision(req: DecisionIn, db=Depends(get_db)):
    row = AgentDecision(**req.payload)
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
