"""ERP workflow facade.

Split deployments forward to the Agent microservice and never import its
execution implementation. The lazy in-process fallback preserves monolith and
test compatibility while the deployment migration is rolled out.
"""
from __future__ import annotations

from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from app.api.deps import get_auth, get_db, require_admin
from app.config import settings

router = APIRouter(prefix="/v1/erp/agent", tags=["erp-agent-workflow"])


async def _forward(
    request: Request,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> Any | None:
    """Forward to Agent when a split-service URL is configured."""
    base_url = settings.AGENT_SERVICE_URL.rstrip("/")
    if not base_url:
        return None
    headers = {
        name: value
        for name, value in request.headers.items()
        if name.lower() in {"authorization", "x-tenant-id", "x-client"}
    }
    async with httpx.AsyncClient(timeout=30.0) as client:
        response = await client.request(
            method,
            f"{base_url}{path}",
            headers=headers,
            json=body,
            params={k: v for k, v in (params or {}).items() if v is not None},
        )
    if response.is_error:
        try:
            payload = response.json()
            detail = (payload.get("detail", response.text)
                      if isinstance(payload, dict) else payload)
        except ValueError:
            detail = response.text
        raise HTTPException(response.status_code, detail)
    return response.json() if response.content else {"ok": True}


@router.post("/workflows", status_code=201)
async def create_workflow(request: Request, req: dict[str, Any],
                          auth=Depends(require_admin), db=Depends(get_db)):
    forwarded = await _forward(request, "POST", "/v1/workflows", body=req)
    if forwarded is not None:
        return forwarded
    from app.api import routes_workflow as base
    return await base.create_workflow(base.WorkflowReq.model_validate(req), auth, db)


@router.get("/workflows")
async def list_workflows(request: Request, auth=Depends(get_auth),
                         db=Depends(get_db)):
    forwarded = await _forward(request, "GET", "/v1/workflows")
    if forwarded is not None:
        return forwarded
    from app.api import routes_workflow as base
    return await base.list_workflows(auth, db)


@router.get("/workflows/{workflow_id}")
async def get_workflow(workflow_id: str, request: Request,
                       auth=Depends(get_auth), db=Depends(get_db)):
    forwarded = await _forward(request, "GET", f"/v1/workflows/{workflow_id}")
    if forwarded is not None:
        return forwarded
    from app.api import routes_workflow as base
    return await base.get_workflow(workflow_id, auth, db)


@router.put("/workflows/{workflow_id}")
async def update_workflow(workflow_id: str, request: Request,
                          req: dict[str, Any], auth=Depends(require_admin),
                          db=Depends(get_db)):
    path = f"/v1/workflows/{workflow_id}"
    forwarded = await _forward(request, "PUT", path, body=req)
    if forwarded is not None:
        return forwarded
    from app.api import routes_workflow as base
    return await base.update_workflow(
        workflow_id, base.WorkflowReq.model_validate(req), auth, db)


@router.delete("/workflows/{workflow_id}")
async def delete_workflow(workflow_id: str, request: Request,
                          auth=Depends(require_admin), db=Depends(get_db)):
    path = f"/v1/workflows/{workflow_id}"
    forwarded = await _forward(request, "DELETE", path)
    if forwarded is not None:
        return forwarded
    from app.api import routes_workflow as base
    return await base.delete_workflow(workflow_id, auth, db)


@router.post("/workflows/{workflow_id}/validate")
async def validate_workflow(workflow_id: str, request: Request,
                            req: dict[str, Any] | None = None,
                            auth=Depends(require_admin), db=Depends(get_db)):
    path = f"/v1/workflows/{workflow_id}/validate"
    forwarded = await _forward(request, "POST", path, body=req)
    if forwarded is not None:
        return forwarded
    from app.api import routes_workflow as base
    parsed = base.WorkflowReq.model_validate(req) if req is not None else None
    return await base.validate_workflow(workflow_id, parsed, auth, db)


@router.post("/workflows/{workflow_id}/runs", status_code=202)
async def trigger_workflow(workflow_id: str, request: Request,
                           req: dict[str, Any], auth=Depends(get_auth),
                           db=Depends(get_db)):
    path = f"/v1/workflows/{workflow_id}/runs"
    forwarded = await _forward(request, "POST", path, body=req)
    if forwarded is not None:
        return forwarded
    from app.api import routes_workflow as base
    return await base.trigger_workflow(
        workflow_id, base.WorkflowTriggerReq.model_validate(req), auth, db)


@router.get("/workflow-runs")
async def list_workflow_runs(request: Request, workflow_id: str | None = None,
                             status: str | None = None, limit: int = 20,
                             offset: int = 0, auth=Depends(get_auth),
                             db=Depends(get_db)):
    params = {"workflow_id": workflow_id, "status": status,
              "limit": limit, "offset": offset}
    forwarded = await _forward(
        request, "GET", "/v1/workflow-runs", params=params)
    if forwarded is not None:
        return forwarded
    from app.api import routes_workflow as base
    return await base.list_workflow_runs(
        workflow_id, status, limit, offset, auth, db)


@router.get("/workflow-runs/{run_id}")
async def get_workflow_run(run_id: str, request: Request,
                           auth=Depends(get_auth), db=Depends(get_db)):
    path = f"/v1/workflow-runs/{run_id}"
    forwarded = await _forward(request, "GET", path)
    if forwarded is not None:
        return forwarded
    from app.api import routes_workflow as base
    return await base.get_workflow_run(run_id, auth, db)


@router.post("/workflow-runs/{run_id}/cancel")
async def cancel_workflow_run(run_id: str, request: Request,
                              auth=Depends(get_auth), db=Depends(get_db)):
    path = f"/v1/workflow-runs/{run_id}/cancel"
    forwarded = await _forward(request, "POST", path)
    if forwarded is not None:
        return forwarded
    from app.api import routes_workflow as base
    return await base.cancel_workflow_run(run_id, auth, db)


@router.post("/workflow-runs/{run_id}/resume")
async def resume_workflow_run(run_id: str, request: Request,
                              auth=Depends(require_admin), db=Depends(get_db)):
    path = f"/v1/workflow-runs/{run_id}/resume"
    forwarded = await _forward(request, "POST", path)
    if forwarded is not None:
        return forwarded
    from app.api import routes_workflow as base
    return await base.resume_workflow_run(run_id, auth, db)
