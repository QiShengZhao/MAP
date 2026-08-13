"""ERP 商户 Agent 工作台 workflow 薄路由。"""
from fastapi import APIRouter, Depends

from app.api import routes_workflow as base
from app.api.deps import get_auth, get_db, require_admin

router = APIRouter(prefix="/v1/erp/agent", tags=["erp-agent-workflow"])


@router.post("/workflows", status_code=201)
async def create_workflow(req: base.WorkflowReq, auth=Depends(require_admin),
                          db=Depends(get_db)):
    return await base.create_workflow(req, auth, db)


@router.get("/workflows")
async def list_workflows(auth=Depends(get_auth), db=Depends(get_db)):
    return await base.list_workflows(auth, db)


@router.get("/workflows/{workflow_id}")
async def get_workflow(workflow_id: str, auth=Depends(get_auth),
                       db=Depends(get_db)):
    return await base.get_workflow(workflow_id, auth, db)


@router.put("/workflows/{workflow_id}")
async def update_workflow(workflow_id: str, req: base.WorkflowReq,
                          auth=Depends(require_admin), db=Depends(get_db)):
    return await base.update_workflow(workflow_id, req, auth, db)


@router.delete("/workflows/{workflow_id}")
async def delete_workflow(workflow_id: str, auth=Depends(require_admin),
                          db=Depends(get_db)):
    return await base.delete_workflow(workflow_id, auth, db)


@router.post("/workflows/{workflow_id}/validate")
async def validate_workflow(workflow_id: str, req: base.WorkflowReq | None = None,
                            auth=Depends(require_admin), db=Depends(get_db)):
    return await base.validate_workflow(workflow_id, req, auth, db)


@router.post("/workflows/{workflow_id}/runs", status_code=202)
async def trigger_workflow(workflow_id: str, req: base.WorkflowTriggerReq,
                           auth=Depends(get_auth), db=Depends(get_db)):
    return await base.trigger_workflow(workflow_id, req, auth, db)


@router.get("/workflow-runs")
async def list_workflow_runs(workflow_id: str | None = None,
                             status: str | None = None,
                             limit: int = 20, offset: int = 0,
                             auth=Depends(get_auth), db=Depends(get_db)):
    return await base.list_workflow_runs(workflow_id, status, limit, offset,
                                         auth, db)


@router.get("/workflow-runs/{run_id}")
async def get_workflow_run(run_id: str, auth=Depends(get_auth),
                           db=Depends(get_db)):
    return await base.get_workflow_run(run_id, auth, db)


@router.post("/workflow-runs/{run_id}/cancel")
async def cancel_workflow_run(run_id: str, auth=Depends(get_auth),
                              db=Depends(get_db)):
    return await base.cancel_workflow_run(run_id, auth, db)


@router.post("/workflow-runs/{run_id}/resume")
async def resume_workflow_run(run_id: str, auth=Depends(require_admin),
                              db=Depends(get_db)):
    return await base.resume_workflow_run(run_id, auth, db)
