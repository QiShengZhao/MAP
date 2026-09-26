import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select, func
from thor_platform import db as db_mod
from thor_platform.db import get_db
from thor_platform.db_bindings import AGENT_CONTROL
from thor_platform.redis_client import get_redis, redis_client
from thor.api.deps import (check_run_access, check_session_access,
                          check_workspace, get_auth)
from thor.domain.models import Session, Message, Run, RunStatus, RunEvent
from thor.control_plane.registry import ControlPlaneRegistry
from thor.execution.run_creation import (
    RunCreationError,
    create_root_run,
    resolve_active_application,
)
from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
from thor.execution.delegation import (
    AgentDelegationError,
    AgentDelegationService,
)
from thor.runtime.agents import AgentRegistry
from thor.platform_services.policy import PolicyService
from thor_platform.config import settings

router = APIRouter(prefix="/v1", tags=["runs"])
log = logging.getLogger(__name__)


@router.get("/applications")
async def list_chat_applications(auth=Depends(get_auth)):
    """List selectable apps in the caller's tenant and agent environment."""
    try:
        async with db_mod.tenant_session_for(
            AGENT_CONTROL, auth.tenant_id,
        ) as control_db:
            views = await ControlPlaneRegistry(control_db).list_applications(
                tenant_id=auth.tenant_id,
                env=settings.THOR_AGENT_ENV,
            )
    except Exception as exc:
        log.exception("chat application registry unavailable")
        raise HTTPException(503, "application registry unavailable") from exc
    return {
        "applications": [
            {"application_id": view.application_id, "name": view.name}
            for view in views if view.status == "active"
        ],
    }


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


@router.post("/messages")
async def create_message(req: CreateMessageReq, auth=Depends(get_auth),
                         db=Depends(get_db)):
    application_id = str(req.application_id or "").strip()
    if not application_id:
        raise HTTPException(400, "application_id is required")
    try:
        await resolve_active_application(
            application_id,
            tenant_id=auth.tenant_id,
            env=settings.THOR_AGENT_ENV,
        )
    except RunCreationError as exc:
        raise HTTPException(404, "application not found") from exc
    workspace = await check_workspace(req.workspace_id, auth, db)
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
        if (session.workspace_id != workspace.id
                or session.user_id != auth.user_id
                or session.application_id != application_id):
            raise HTTPException(404, "session not found")
    else:
        session = Session(tenant_id=auth.tenant_id, workspace_id=req.workspace_id,
                          user_id=auth.user_id, title=req.content[:60],
                          application_id=application_id)
        db.add(session)
        await db.flush()

    agents = await AgentRegistry.load(
        db, auth.tenant_id, application_id=application_id)
    requested_name = str((req.agent_config or {}).get("agent") or "").strip()
    agent = agents.get(requested_name or agents.default_name)
    result = await create_root_run(
        db,
        tenant_id=auth.tenant_id,
        user_id=auth.user_id,
        application_id=application_id,
        workspace_id=workspace.id,
        session=session,
        agent=agent,
        agent_config=req.agent_config,
        input_text=req.content,
    )
    try:
        await ExecutionDispatchOutboxRelay.dispatch_due(
            limit=1, execution_id=result.run_id)
    except Exception:
        log.warning(
            "root run dispatch relay unavailable; run_id=%s", result.run_id)
    return {"session_id": result.session_id, "message_id": result.message_id,
            "run_id": result.run_id, "application_id": result.application_id}

@router.get("/runs/{run_id}")
async def get_run(run_id: str, auth=Depends(get_auth), db=Depends(get_db)):
    run = await check_run_access(run_id, auth, db)
    return {"id": run.id, "status": run.status.value, "usage": run.usage,
            "error": run.error, "created_at": run.created_at,
            "application_id": run.application_id}

@router.post("/runs/{run_id}/cancel")
async def cancel_run(run_id: str, auth=Depends(get_auth), db=Depends(get_db)):
    await check_run_access(run_id, auth, db)
    try:
        child_run_ids = await AgentDelegationService.cancel_waiting_parent(
            db, tenant_id=auth.tenant_id, parent_run_id=run_id)
        await db.commit()
    except AgentDelegationError as exc:
        await db.rollback()
        raise HTTPException(409, str(exc)) from exc
    await redis_client.set(f"cancel:run:{run_id}", "1", ex=3600)
    for child_run_id in child_run_ids:
        await redis_client.set(
            f"cancel:run:{child_run_id}", "1", ex=3600)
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
