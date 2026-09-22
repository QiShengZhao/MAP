import hashlib
import json

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, func
from thor_platform.db import get_db
from thor_platform.redis_client import get_redis, redis_client
from thor.api.deps import (check_run_access, check_session_access,
                          check_workspace, get_auth)
from thor.domain.models import Session, Message, Run, RunStatus, RunEvent
from thor.execution.invocations import InvocationService
from thor.runtime.agents import AgentRegistry
from thor.scheduling.queue import RunQueue
from thor.platform_services.policy import PolicyService
from thor_platform.config import settings

router = APIRouter(prefix="/v1", tags=["runs"])


async def check_risk_gates(tenant_id: str, db) -> None:
    r = await get_redis()
    paused = await r.get(f"risk:paused:{tenant_id}")
    if paused:
        info = json.loads(paused)
        raise HTTPException(403,
                            f"tenant paused by risk control: {info.get('reason', '')}")
    throttle = await r.get(f"risk:throttle:{tenant_id}")
    if throttle:
        limit = json.loads(throttle)["max_concurrent_runs"]
        running = (await db.execute(select(func.count()).select_from(Run).where(
            Run.tenant_id == tenant_id,
            Run.status.in_([RunStatus.queued, RunStatus.running,
                            RunStatus.awaiting_approval,
                            RunStatus.waiting_children])))).scalar()
        if running >= limit:
            raise HTTPException(429, "tenant throttled by risk control",
                                headers={"Retry-After": "60"})

class CreateMessageReq(BaseModel):
    workspace_id: str
    session_id: str | None = None
    content: str
    agent_config: dict = {}
    application_id: str = ""


async def _agent_invocation_facts(db, tenant_id: str, agent_config: dict) -> tuple[str, str, str]:
    """Resolve the same Agent target the Runner will select and hash its facts."""
    agents = await AgentRegistry.load(db, tenant_id)
    requested_name = str((agent_config or {}).get("agent") or "").strip()
    agent = agents.get(requested_name or agents.default_name)
    definition = {
        "definition_id": agent.definition_id,
        "name": agent.name,
        "instructions": agent.instructions,
        "model": agent.model,
        "tool_names": agent.tool_names,
        "handoffs": agent.handoffs,
        "run_agent_config": agent_config or {},
    }
    digest = hashlib.sha256(
        json.dumps(definition, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    version = "builtin:legacy" if agent.definition_id == "builtin:default" else "legacy:unversioned"
    return agent.definition_id, version, f"sha256:{digest}"

@router.post("/messages")
async def create_message(req: CreateMessageReq, auth=Depends(get_auth),
                         db=Depends(get_db)):
    await check_workspace(req.workspace_id, auth, db)
    await check_risk_gates(auth.tenant_id, db)
    # 并发配额
    policy = await PolicyService.get(db, auth.tenant_id)
    active = (await db.execute(select(func.count()).select_from(Run).where(
        Run.tenant_id == auth.tenant_id,
        Run.status.in_([RunStatus.queued, RunStatus.running,
                        RunStatus.awaiting_approval,
                        RunStatus.waiting_children])))).scalar()
    if active >= policy.max_concurrent_runs:
        raise HTTPException(429, "concurrent run quota exceeded")

    if req.session_id:
        session = await check_session_access(req.session_id, auth, db)
        if session.workspace_id != req.workspace_id:
            raise HTTPException(404, "session not found")
    else:
        session = Session(tenant_id=auth.tenant_id, workspace_id=req.workspace_id,
                          user_id=auth.user_id, title=req.content[:60],
                          application_id=req.application_id)
        db.add(session)
        await db.flush()

    run = Run(tenant_id=auth.tenant_id, session_id=session.id,
              user_id=auth.user_id, agent_config=req.agent_config,
              application_id=req.application_id)
    db.add(run)
    await db.flush()
    target_id, target_version, definition_digest = await _agent_invocation_facts(
        db, auth.tenant_id, req.agent_config)
    invocation = await InvocationService.create_root(
        db,
        tenant_id=auth.tenant_id,
        execution_kind="run",
        execution_id=run.id,
        application_id=run.application_id,
        environment=settings.ENV,
        task_revision=0,
        target_kind="agent",
        target_id=target_id,
        target_version=target_version,
        definition_digest=definition_digest,
        callsite_id="api:create_message",
    )
    run.invocation_id = invocation.id
    msg = Message(tenant_id=auth.tenant_id, session_id=session.id,
                  run_id=run.id, role="user", content={"text": req.content})
    db.add(msg)
    await db.commit()
    await RunQueue.enqueue(auth.tenant_id, run.id, req.workspace_id,
                           application_id=req.application_id)
    return {"session_id": session.id, "message_id": msg.id, "run_id": run.id,
            "application_id": run.application_id}

@router.get("/runs/{run_id}")
async def get_run(run_id: str, auth=Depends(get_auth), db=Depends(get_db)):
    run = await check_run_access(run_id, auth, db)
    return {"id": run.id, "status": run.status.value, "usage": run.usage,
            "error": run.error, "created_at": run.created_at,
            "application_id": run.application_id}

@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str, auth=Depends(get_auth), db=Depends(get_db)):
    await check_run_access(run_id, auth, db)
    await redis_client.set(f"cancel:run:{run_id}", "1", ex=3600)
    return {"ok": True}

@router.get("/runs/{run_id}/events")
async def list_run_events(run_id: str, after_seq: int = 0,
                          auth=Depends(get_auth), db=Depends(get_db)):
    await check_run_access(run_id, auth, db)
    rows = (await db.execute(select(RunEvent)
        .where(RunEvent.run_id == run_id, RunEvent.seq > after_seq)
        .order_by(RunEvent.seq))).scalars().all()
    return [{"seq": e.seq, "type": e.type, "payload": e.payload,
             "ts": e.created_at.isoformat()} for e in rows]

@router.get("/sessions/{session_id}/messages")
async def list_messages(session_id: str, auth=Depends(get_auth),
                        db=Depends(get_db)):
    await check_session_access(session_id, auth, db)
    rows = (await db.execute(select(Message)
        .where(Message.session_id == session_id)
        .order_by(Message.created_at))).scalars().all()
    run_ids = {m.run_id for m in rows if m.run_id}
    run_status = {}
    if run_ids:
        runs = (await db.execute(select(Run).where(Run.id.in_(run_ids)))).scalars().all()
        run_status = {r.id: r.status.value for r in runs}
    return [{"id": m.id, "role": m.role, "content": m.content,
             "run_id": m.run_id,
             "run_status": run_status.get(m.run_id) if m.run_id else None}
            for m in rows]
