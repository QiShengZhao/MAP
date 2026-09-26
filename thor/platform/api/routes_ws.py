import asyncio, json, logging
from datetime import datetime
from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from thor_platform.db import SessionLocal, set_tenant_context
from thor_platform.redis_client import redis_client
from thor.api.deps import AuthContext, check_run_access, check_session_access
from thor.security.access_denial import is_platform_admin_denied, is_user_denied
from thor.security.jwt_keys import verify
from thor.domain.models import (ApprovalRequest, ApprovalStatus, Message, Run,
                                RunEvent, RunStatus, Session, TenantMember,
                                Workspace, WorkspaceMember)
from thor.execution.run_creation import (
    RunCreationError,
    create_root_run,
    resolve_active_application,
)
from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
from thor.runtime.agents import AgentRegistry
from thor.llm_runtime.approval import ApprovalService
from thor_platform.config import settings

router = APIRouter()
log = logging.getLogger(__name__)


async def _terminal_run_event(db, *, tenant_id: str,
                              run_id: str) -> dict | None:
    run = await db.scalar(select(Run).where(
        Run.id == run_id,
        Run.tenant_id == tenant_id,
    ))
    if not run:
        return None
    status = getattr(run.status, "value", str(run.status))
    if status not in {"completed", "failed", "cancelled"}:
        return None
    event_type = f"run.{status}"
    event = await db.scalar(select(RunEvent).where(
        RunEvent.tenant_id == tenant_id,
        RunEvent.run_id == run_id,
        RunEvent.type == event_type,
    ).order_by(RunEvent.seq.desc()).limit(1))
    if event is None:
        return None
    return {"seq": event.seq, "type": event.type, "payload": event.payload}


async def forward_run_events(ws, *, tenant_id: str, run_id: str) -> None:
    """Forward live events and recover terminal events missed by Pub/Sub."""
    channel = f"tenant:{tenant_id}:run:{run_id}:events"
    pubsub = redis_client.pubsub()
    await pubsub.subscribe(channel)
    try:
        while True:
            message = await pubsub.get_message(
                ignore_subscribe_messages=True, timeout=30)
            if message is None:
                async with SessionLocal() as db:
                    await set_tenant_context(db, tenant_id)
                    event = await _terminal_run_event(
                        db, tenant_id=tenant_id, run_id=run_id)
                if event is None:
                    continue
            else:
                event = json.loads(message["data"])
            await ws.send_json({
                "type": "run.event",
                "run_id": run_id,
                "seq": event["seq"],
                "event": event["type"],
                "data": event.get("payload", {}),
            })
            if event["type"] in {
                "run.completed", "run.failed", "run.cancelled",
            }:
                return
    finally:
        await pubsub.unsubscribe(channel)
        await pubsub.close()


async def authenticate_websocket(token, requested_tenant_id, db):
    claims = verify(token)
    if claims.get("typ") != "access":
        raise ValueError("websocket requires an access token")
    if claims.get("tid") != requested_tenant_id:
        raise ValueError("tenant mismatch")
    if await redis_client.exists(f"jwt:revoked:{claims['jti']}"):
        raise ValueError("token revoked")
    if await is_user_denied(redis_client, claims["sub"]):
        raise ValueError("account disabled")
    await set_tenant_context(db, claims["tid"])
    member = (await db.execute(select(TenantMember).where(
        TenantMember.tenant_id == claims["tid"],
        TenantMember.user_id == claims["sub"]))).scalar_one_or_none()
    if not member:
        raise ValueError("tenant membership inactive")
    return AuthContext(
        user_id=claims["sub"], tenant_id=claims["tid"],
        role=member.role, jti=claims["jti"],
        is_platform_admin=(bool(claims.get("padm")) and not
                           await is_platform_admin_denied(
                               redis_client, claims["sub"])),
    )


async def validate_workspace_access(workspace_id, auth, db):
    workspace = await db.scalar(select(Workspace).where(
        Workspace.id == workspace_id,
        Workspace.tenant_id == auth.tenant_id))
    if not workspace:
        raise ValueError("workspace not found")
    if not auth.is_admin:
        membership = await db.scalar(select(WorkspaceMember).where(
            WorkspaceMember.workspace_id == workspace_id,
            WorkspaceMember.user_id == auth.user_id))
        if not membership:
            raise ValueError("workspace access denied")
    return workspace


async def handle_message_create(frame, *, auth, db, send_json):
    """Handle one message.create command on the caller's active event loop."""
    application_id = str(frame.get("application_id") or "").strip()
    if not application_id:
        await send_json({"type": "error", "error": "application_id is required"})
        return None
    try:
        await resolve_active_application(
            application_id,
            tenant_id=auth.tenant_id,
            env=settings.THOR_AGENT_ENV,
        )
    except RunCreationError:
        await send_json({"type": "error", "error": "application not found"})
        return None
    sid = frame.get("session_id")
    if sid:
        try:
            session = await check_session_access(sid, auth, db)
        except HTTPException:
            await send_json({"type": "error", "error": "session not found"})
            return None
        requested_workspace = frame.get("workspace_id")
        if (requested_workspace
                and requested_workspace != session.workspace_id):
            await send_json({"type": "error", "error": "session not found"})
            return None
        if session.user_id != auth.user_id:
            await send_json({"type": "error", "error": "session not found"})
            return None
        try:
            workspace = await validate_workspace_access(
                session.workspace_id, auth, db)
        except ValueError as exc:
            await send_json({"type": "error", "error": str(exc)})
            return None
        if session.application_id != application_id:
            await send_json({"type": "error", "error": "session not found"})
            return None
    else:
        workspace_id = str(frame.get("workspace_id") or "").strip()
        try:
            workspace = await validate_workspace_access(workspace_id, auth, db)
        except ValueError as exc:
            await send_json({"type": "error", "error": str(exc)})
            return None
        session = Session(
            tenant_id=auth.tenant_id,
            workspace_id=workspace.id,
            user_id=auth.user_id,
            application_id=application_id,
            title=str(frame.get("content") or "")[:60],
        )
        db.add(session)
        await db.flush()

    agent_config = frame.get("agent_config", {})
    agents = await AgentRegistry.load(
        db, auth.tenant_id, application_id=application_id)
    requested_name = str((agent_config or {}).get("agent") or "").strip()
    agent = agents.get(requested_name or agents.default_name)
    result = await create_root_run(
        db,
        tenant_id=auth.tenant_id,
        user_id=auth.user_id,
        application_id=application_id,
        workspace_id=workspace.id,
        session=session,
        agent=agent,
        agent_config=agent_config,
        input_text=frame["content"],
    )
    try:
        await ExecutionDispatchOutboxRelay.dispatch_due(
            limit=1, execution_id=result.run_id)
    except Exception:
        log.warning(
            "root run dispatch relay unavailable; run_id=%s", result.run_id)
    await send_json({"type": "run.created", "run_id": result.run_id,
                     "session_id": result.session_id})
    return result


@router.websocket("/v1/ws")
async def websocket_endpoint(ws: WebSocket):
    await ws.accept()
    try:
        frame = json.loads(await asyncio.wait_for(ws.receive_text(), timeout=10))
        assert frame.get("type") == "auth"
        tenant_id = frame["tenant_id"]
        async with SessionLocal() as db:
            auth = await authenticate_websocket(frame["token"], tenant_id, db)
        user_id = auth.user_id
    except Exception:
        await ws.close(code=4401); return
    await ws.send_json({"type": "auth.ok"})

    subscriptions = {}

    try:
        while True:
            frame = json.loads(await ws.receive_text())
            # A websocket can outlive the short HTTP request that originally
            # authenticated it.  Re-check the shared account marker before
            # accepting each client command so a disable is effective on an
            # already connected client as well.
            if await is_user_denied(redis_client, user_id):
                await ws.close(code=4403)
                break
            if auth.is_platform_admin and await is_platform_admin_denied(
                    redis_client, user_id):
                auth.is_platform_admin = False
            t = frame.get("type")
            if t == "message.create":
                async with SessionLocal() as db:
                    await set_tenant_context(db, tenant_id)
                    result = await handle_message_create(
                        frame, auth=auth, db=db, send_json=ws.send_json)
                if result is None:
                    continue
                subscriptions[result.run_id] = asyncio.create_task(
                    forward_run_events(
                        ws, tenant_id=tenant_id, run_id=result.run_id))
            elif t == "run.subscribe":
                rid = frame["run_id"]
                if rid not in subscriptions:
                    async with SessionLocal() as db:
                        await set_tenant_context(db, tenant_id)
                        try:
                            await check_run_access(rid, auth, db)
                        except HTTPException:
                            await ws.send_json({"type": "error",
                                                "error": "run not found"})
                            continue
                    subscriptions[rid] = asyncio.create_task(
                        forward_run_events(
                            ws, tenant_id=tenant_id, run_id=rid))
            elif t == "approval.decide" and auth.is_admin:
                async with SessionLocal() as db:
                    await set_tenant_context(db, tenant_id)
                    a = await db.get(ApprovalRequest, frame["approval_id"])
                    if a and a.tenant_id == tenant_id and \
                            a.status == ApprovalStatus.pending:
                        a.status = (ApprovalStatus.approved if frame["approved"]
                                    else ApprovalStatus.rejected)
                        a.decided_by, a.decided_at = user_id, datetime.utcnow()
                        await db.commit()
                        await ApprovalService.notify(
                            tenant_id, a.run_id, a.tool_call_id,
                            frame["approved"], user_id)
                        await ws.send_json({"type": "approval.ok",
                                            "approval_id": a.id})
            elif t == "ping":
                await ws.send_json({"type": "pong"})
    except WebSocketDisconnect:
        pass
    finally:
        for task in subscriptions.values():
            task.cancel()
