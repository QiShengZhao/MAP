from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from sqlalchemy import select
from thor_platform.db import get_db
from thor.api.deps import check_session_access, get_auth, require_admin
from thor.domain.models import SandboxSession, Session, WorkspaceMember
from thor.llm_runtime.sandbox import SandboxManager, Sandbox

router = APIRouter(prefix="/v1/sandboxes", tags=["sandbox"])

@router.get("")
async def list_sandboxes(auth=Depends(get_auth), db=Depends(get_db)):
    q = select(SandboxSession).where(
        SandboxSession.tenant_id == auth.tenant_id)
    if not auth.is_admin:
        q = (q.join(Session, Session.id == SandboxSession.session_id)
             .join(WorkspaceMember,
                   WorkspaceMember.workspace_id == Session.workspace_id)
             .where(WorkspaceMember.user_id == auth.user_id,
                    WorkspaceMember.tenant_id == auth.tenant_id))
    rows = (await db.execute(q)).scalars().all()
    return [{"id": s.id, "session_id": s.session_id, "pod": s.pod_name,
             "status": s.status, "created_at": s.created_at.isoformat()}
            for s in rows]

@router.delete("/{session_id}")
async def terminate_sandbox(session_id: str, auth=Depends(get_auth),
                            db=Depends(get_db)):
    await check_session_access(session_id, auth, db)
    await SandboxManager.terminate(auth.tenant_id, session_id)
    return {"ok": True}

class ExecReq(BaseModel):
    command: str
    timeout: int = 60

@router.post("/{session_id}/exec")
async def debug_exec(session_id: str, req: ExecReq,
                     auth=Depends(require_admin), db=Depends(get_db)):
    row = (await db.execute(select(SandboxSession).where(
        SandboxSession.session_id == session_id,
        SandboxSession.tenant_id == auth.tenant_id,
        SandboxSession.status == "running"))).scalar_one_or_none()
    if not row:
        raise HTTPException(404, "sandbox not running")
    sbx = Sandbox(row.namespace, row.pod_name)
    return {"output": await sbx.exec(req.command, timeout=req.timeout)}
