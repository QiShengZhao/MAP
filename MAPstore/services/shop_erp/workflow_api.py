"""ERP workflow facade backed exclusively by the Agent microservice."""
from __future__ import annotations

from typing import Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Request

from thor_platform.config import settings
from MAPstore.runtime.auth import get_auth, require_admin

router = APIRouter(prefix="/v1/erp/agent", tags=["erp-agent-workflow"])


async def _forward(
    request: Request,
    method: str,
    path: str,
    *,
    body: dict[str, Any] | None = None,
    params: dict[str, Any] | None = None,
) -> Any:
    """Forward to Agent; missing configuration is a deployment error."""
    base_url = settings.AGENT_SERVICE_URL.rstrip("/")
    if not base_url:
        raise HTTPException(503, "AGENT_SERVICE_URL is required")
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
                          auth=Depends(require_admin)):
    return await _forward(request, "POST", "/v1/workflows", body=req)


@router.get("/workflows")
async def list_workflows(request: Request, auth=Depends(get_auth)):
    return await _forward(request, "GET", "/v1/workflows")


@router.get("/workflows/{workflow_id}")
async def get_workflow(workflow_id: str, request: Request,
                       auth=Depends(get_auth)):
    return await _forward(request, "GET", f"/v1/workflows/{workflow_id}")


@router.put("/workflows/{workflow_id}")
async def update_workflow(workflow_id: str, request: Request,
                          req: dict[str, Any], auth=Depends(require_admin)):
    path = f"/v1/workflows/{workflow_id}"
    return await _forward(request, "PUT", path, body=req)


@router.delete("/workflows/{workflow_id}")
async def delete_workflow(workflow_id: str, request: Request,
                          auth=Depends(require_admin)):
    path = f"/v1/workflows/{workflow_id}"
    return await _forward(request, "DELETE", path)


@router.post("/workflows/{workflow_id}/validate")
async def validate_workflow(workflow_id: str, request: Request,
                            req: dict[str, Any] | None = None,
                            auth=Depends(require_admin)):
    path = f"/v1/workflows/{workflow_id}/validate"
    return await _forward(request, "POST", path, body=req)


@router.post("/workflows/{workflow_id}/runs", status_code=202)
async def trigger_workflow(workflow_id: str, request: Request,
                           req: dict[str, Any], auth=Depends(require_admin)):
    path = f"/v1/workflows/{workflow_id}/runs"
    return await _forward(request, "POST", path, body=req)


@router.get("/workflow-runs")
async def list_workflow_runs(request: Request, workflow_id: str | None = None,
                             status: str | None = None, limit: int = 20,
                             offset: int = 0, auth=Depends(get_auth)):
    params = {"workflow_id": workflow_id, "status": status,
              "limit": limit, "offset": offset}
    return await _forward(
        request, "GET", "/v1/workflow-runs", params=params)


@router.get("/workflow-runs/{run_id}")
async def get_workflow_run(run_id: str, request: Request,
                           auth=Depends(get_auth)):
    path = f"/v1/workflow-runs/{run_id}"
    return await _forward(request, "GET", path)


@router.post("/workflow-runs/{run_id}/cancel")
async def cancel_workflow_run(run_id: str, request: Request,
                              auth=Depends(require_admin)):
    path = f"/v1/workflow-runs/{run_id}/cancel"
    return await _forward(request, "POST", path)


@router.post("/workflow-runs/{run_id}/resume")
async def resume_workflow_run(run_id: str, request: Request,
                              auth=Depends(require_admin)):
    path = f"/v1/workflow-runs/{run_id}/resume"
    return await _forward(request, "POST", path)
