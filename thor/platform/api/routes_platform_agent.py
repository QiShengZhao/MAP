"""平台级 Agent/Workflow 控制：跨租户查看、停用、恢复。"""
from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import select

from thor.api.deps import AuthContext, require_platform_admin
from thor.domain.models import WorkflowDef, WorkflowRun
from thor_platform.db import get_db

router = APIRouter(prefix="/v1/platform/agent", tags=["platform-agent"])
padm = Depends(require_platform_admin)


def _wf(w: WorkflowDef) -> dict:
    return {
        "id": w.id, "tenant_id": w.tenant_id, "name": w.name,
        "description": w.description, "nodes": w.nodes, "edges": w.edges,
        "enabled": w.enabled, "on_complete": w.on_complete or [],
        "created_at": w.created_at.isoformat() if w.created_at else "",
        "updated_at": w.updated_at.isoformat() if w.updated_at else "",
    }


@router.get("/workflows")
async def list_workflows(auth: AuthContext = padm, db=Depends(get_db)):
    rows = (await db.execute(select(WorkflowDef).order_by(
        WorkflowDef.created_at.desc()).limit(200))).scalars().all()
    return [_wf(w) for w in rows]


@router.get("/workflow-runs")
async def list_workflow_runs(tenant_id: str | None = None,
                             limit: int = 100,
                             auth: AuthContext = padm, db=Depends(get_db)):
    stmt = select(WorkflowRun).order_by(WorkflowRun.created_at.desc()).limit(min(limit, 200))
    if tenant_id:
        stmt = stmt.where(WorkflowRun.tenant_id == tenant_id)
    rows = (await db.execute(stmt)).scalars().all()
    return [{
        "id": r.id, "tenant_id": r.tenant_id, "workflow_id": r.workflow_id,
        "status": r.status, "trigger": r.trigger, "error": r.error,
        "parent_run_id": r.parent_run_id,
        "started_at": r.started_at.isoformat() if r.started_at else "",
        "finished_at": r.finished_at.isoformat() if r.finished_at else "",
        "created_at": r.created_at.isoformat() if r.created_at else "",
    } for r in rows]


async def _get_workflow(db, workflow_id: str) -> WorkflowDef:
    wf = await db.get(WorkflowDef, workflow_id)
    if not wf:
        raise HTTPException(404, "workflow not found")
    return wf


@router.post("/workflows/{workflow_id}/disable")
async def disable_workflow(workflow_id: str, auth: AuthContext = padm,
                           db=Depends(get_db)):
    wf = await _get_workflow(db, workflow_id)
    wf.enabled = False
    db.info["version_created_by"] = auth.user_id
    db.info["version_change_reason"] = "platform-admin disable"
    await db.commit()
    return {"ok": True, "enabled": False}


@router.post("/workflows/{workflow_id}/enable")
async def enable_workflow(workflow_id: str, auth: AuthContext = padm,
                          db=Depends(get_db)):
    wf = await _get_workflow(db, workflow_id)
    wf.enabled = True
    db.info["version_created_by"] = auth.user_id
    db.info["version_change_reason"] = "platform-admin enable"
    await db.commit()
    return {"ok": True, "enabled": True}
