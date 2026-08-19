"""Read-only RSI operations surface (3C6-4).

The console pages consume these endpoints instead of embedding fixtures.  This
module deliberately exposes no apply/approve mutation: candidate approval and
deployment remain the existing gate/audit paths.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select

from app.api.deps import AuthContext, require_platform_admin
from app.domain.optimization_models import (OptimizationCandidateRecord,
                                            OptimizationJobRecord)
from app.domain.rsi_models import RsiDeploymentRecord
from app.domain.version_models import PlaybookVersion
from agent.engine.rsi.pacing import PacingPolicy
from app.infra.db import get_db
from app.config import settings

router = APIRouter(prefix="/v1/rsi", tags=["rsi-operations"])
padm = Depends(require_platform_admin)


def _effective_tenant(auth: AuthContext, tenant_id: str | None) -> str:
    """Platform admin may inspect an explicit tenant; default is own tenant.

    Never treating an omitted tenant as "all tenants" keeps the operations
    pages tenant-isolated by default while preserving an explicit platform
    admin cross-tenant audit query.
    """
    return tenant_id or auth.tenant_id


@router.get("/playbooks")
async def list_playbooks(tenant_id: str | None = Query(None), limit: int = Query(100, ge=1, le=500),
                         auth: AuthContext = padm, db=Depends(get_db)):
    effective_tenant = _effective_tenant(auth, tenant_id)
    q = select(PlaybookVersion).order_by(PlaybookVersion.created_at.desc()).limit(limit)
    q = q.where(PlaybookVersion.tenant_id == effective_tenant)
    rows = (await db.scalars(q)).all()
    return {"playbooks": [{
        "id": row.id, "tenant_id": row.tenant_id, "entity_id": row.entity_id,
        "playbook_id": row.playbook_id, "version": row.version,
        "content_snapshot": row.content_snapshot,
        "created_by": row.created_by, "change_reason": row.change_reason,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    } for row in rows]}


@router.get("/deployments")
async def list_deployments(tenant_id: str | None = Query(None), limit: int = Query(100, ge=1, le=500),
                           auth: AuthContext = padm, db=Depends(get_db)):
    effective_tenant = _effective_tenant(auth, tenant_id)
    q = select(RsiDeploymentRecord).order_by(
        RsiDeploymentRecord.deployed_at.desc()).limit(limit)
    q = q.where(RsiDeploymentRecord.tenant_id == effective_tenant)
    rows = (await db.scalars(q)).all()
    return {"deployments": [{
        "id": row.id, "tenant_id": row.tenant_id, "env": row.env,
        "resource_key": row.resource_key, "level": row.level,
        "change_summary": row.change_summary,
        "deployed_at": row.deployed_at.isoformat() if row.deployed_at else None,
    } for row in rows]}


@router.get("/jobs")
async def list_optimization_jobs(tenant_id: str | None = Query(None), limit: int = Query(100, ge=1, le=500),
                                  auth: AuthContext = padm, db=Depends(get_db)):
    effective_tenant = _effective_tenant(auth, tenant_id)
    q = select(OptimizationJobRecord).order_by(
        OptimizationJobRecord.updated_at.desc()).limit(limit)
    q = q.where(OptimizationJobRecord.tenant_id == effective_tenant)
    jobs = (await db.scalars(q)).all()
    job_ids = [row.id for row in jobs]
    candidates = []
    if job_ids:
        cq = select(OptimizationCandidateRecord).where(
            OptimizationCandidateRecord.job_id.in_(job_ids))
        candidates = (await db.scalars(cq)).all()
    by_job: dict[str, list[dict]] = {job_id: [] for job_id in job_ids}
    for row in candidates:
        by_job.setdefault(row.job_id, []).append({
            "id": row.id, "candidate_key": row.candidate_key,
            "change_type": row.change_type, "rsi_level": row.rsi_level,
            "target": row.target, "status": row.status, "score": row.score,
            "reward": row.reward, "rank": row.rank,
            "failure_reason": row.failure_reason, "applied": row.applied,
            "human_confirmed_by": row.human_confirmed_by,
            "human_confirmed_at": row.human_confirmed_at,
            "human_confirmed_role": row.human_confirmed_role,
        })
    return {"jobs": [{
        "id": row.id, "tenant_id": row.tenant_id, "kind": row.kind,
        "status": row.status, "objective_metric": row.objective_metric,
        "objective_direction": row.objective_direction,
        "objective_description": row.objective_description,
        "search_space": row.search_space, "candidates": by_job.get(row.id, []),
        "created_at": row.created_at.isoformat() if row.created_at else None,
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    } for row in jobs]}


@router.get("/pacing")
async def pacing_quota(env: str = Query("prod", min_length=1, max_length=16),
                       tenant_id: str | None = Query(None),
                       auth: AuthContext = padm, db=Depends(get_db)):
    """Return policy + persisted trailing-window usage; no client estimation."""
    effective_tenant = _effective_tenant(auth, tenant_id)
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    window_start = now - timedelta(days=7)
    count = await db.scalar(select(func.count()).select_from(
        RsiDeploymentRecord).where(
            RsiDeploymentRecord.tenant_id == effective_tenant,
            RsiDeploymentRecord.env == env,
            RsiDeploymentRecord.deployed_at >= window_start,
            RsiDeploymentRecord.deployed_at <= now))
    cap = settings.RSI_SIM_WEEKLY_CAP if env == "sim" else settings.RSI_WEEKLY_CAP
    # Reuse the engine's policy authority so the operations readout observes
    # the same hard floor (including interval_factor >= 2) as apply gates.
    policy = PacingPolicy(weekly_cap=cap,
                          interval_factor=settings.RSI_INTERVAL_FACTOR)
    return {
        "tenant_id": effective_tenant,
        "env": env,
        "policy": {"weekly_cap": policy.weekly_cap,
                   "interval_factor": policy.interval_factor},
        "usage": {
            "window_start": window_start.isoformat(),
            "window_end": now.isoformat(),
            "deployed_count": int(count or 0),
            "remaining": max(0, cap - int(count or 0)),
        },
    }
