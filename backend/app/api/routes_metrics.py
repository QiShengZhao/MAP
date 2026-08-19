"""Metric Registry API (3I0)."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from app.analytics.metrics.registry import registry
from app.api.deps import AuthContext, get_auth, require_platform_admin
from app.infra.db import get_db
from app.infra.metric_repo import (MetricAlreadyExistsError, MetricApproval,
                                   MetricApprovalRequired,
                                   MetricDefinitionError,
                                   MetricNotFoundError)

router = APIRouter(prefix="/v1/metrics", tags=["metric-registry"])
padm = Depends(require_platform_admin)


class MetricCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    display_name: str = Field(min_length=1, max_length=128)
    business_definition: str = Field(min_length=1)
    calc_sql: str = Field(min_length=1)
    dimensions: list[str] = Field(min_length=1)
    depends_on_tables: list[str] = Field(min_length=1)
    owner: str = Field(min_length=1, max_length=64)
    status: str = "active"


class MetricUpdateIn(BaseModel):
    display_name: str | None = Field(None, min_length=1, max_length=128)
    business_definition: str | None = Field(None, min_length=1)
    calc_sql: str | None = Field(None, min_length=1)
    dimensions: list[str] | None = Field(None, min_length=1)
    depends_on_tables: list[str] | None = Field(None, min_length=1)
    owner: str | None = Field(None, min_length=1, max_length=64)
    status: str | None = None
    approved_by: str | None = None
    approval_reason: str | None = None
    proposal_ref: str = ""


def _metric(row) -> dict:
    return {
        "id": row.id, "name": row.name, "display_name": row.display_name,
        "business_definition": row.business_definition, "calc_sql": row.calc_sql,
        "dimensions": list(row.dimensions or []),
        "depends_on_tables": list(row.depends_on_tables or []),
        "owner": row.owner, "version": row.current_version, "status": row.status,
        "created_at": row.created_at, "updated_at": row.updated_at,
    }


def _registry_error(exc: Exception) -> HTTPException:
    if isinstance(exc, MetricNotFoundError):
        return HTTPException(404, str(exc))
    if isinstance(exc, MetricAlreadyExistsError):
        return HTTPException(409, str(exc))
    if isinstance(exc, MetricApprovalRequired):
        return HTTPException(403, str(exc))
    if isinstance(exc, MetricDefinitionError):
        return HTTPException(422, str(exc))
    return HTTPException(422, str(exc))


@router.get("")
async def list_metrics(auth: AuthContext = Depends(get_auth), db=Depends(get_db)):
    return {"metrics": [_metric(row) for row in await registry.list(db)]}


@router.get("/{name}")
async def get_metric(name: str, auth: AuthContext = Depends(get_auth), db=Depends(get_db)):
    row = await registry.get(db, name)
    if row is None:
        raise HTTPException(404, f"metric not registered: {name!r}")
    return _metric(row)


@router.post("", status_code=201)
async def create_metric(req: MetricCreateIn, auth: AuthContext = padm,
                        db=Depends(get_db)):
    try:
        row = await registry.register(db, **req.model_dump())
        await db.commit()
        return _metric(row)
    except Exception as exc:
        await db.rollback()
        raise _registry_error(exc) from exc


@router.post("/seed-core", status_code=201)
async def seed_core_metrics(auth: AuthContext = padm, db=Depends(get_db)):
    try:
        rows = await registry.seed_core(db)
        await db.commit()
        return {"metrics": [_metric(row) for row in rows]}
    except Exception as exc:
        await db.rollback()
        raise _registry_error(exc) from exc


@router.put("/{name}")
async def update_metric(name: str, req: MetricUpdateIn, auth: AuthContext = padm,
                        db=Depends(get_db)):
    payload = req.model_dump(exclude_none=True)
    approved_by = payload.pop("approved_by", None)
    approval_reason = payload.pop("approval_reason", None)
    proposal_ref = payload.pop("proposal_ref", "")
    approval = None
    if approved_by is not None or approval_reason is not None:
        approval = MetricApproval(approved_by=approved_by or "",
                                  reason=approval_reason or "",
                                  proposal_ref=proposal_ref)
    try:
        row = await registry.update(db, name=name, approval=approval,
                                    created_by=auth.user_id, **payload)
        await db.commit()
        return _metric(row)
    except Exception as exc:
        await db.rollback()
        raise _registry_error(exc) from exc


@router.get("/{name}/versions/{version}")
async def get_metric_version(name: str, version: int,
                             auth: AuthContext = Depends(get_auth),
                             db=Depends(get_db)):
    row = await registry.version(db, name=name, version=version)
    if row is None:
        raise HTTPException(404, f"metric version not found: {name!r} v{version}")
    return {
        "name": name, "version": row.version, "calc_sql": row.calc_sql,
        "business_definition": row.business_definition,
        "dimensions": list(row.dimensions or []),
        "depends_on_tables": list(row.depends_on_tables or []),
        "change_reason": row.change_reason, "created_by": row.created_by,
        "created_at": row.created_at,
    }
