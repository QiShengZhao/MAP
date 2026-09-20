"""Experiment Service API (3D0/3D1).

The route layer only validates HTTP shapes and maps service errors.  Assignment
and holdout policy remain in ``agent.intelligence.experiment.service`` so other
consumers (runner/data jobs) cannot create a second authority.
"""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from thor.api.deps import AuthContext, require_platform_admin
from thor.domain.intelligence_models import (Assignment, Experiment,
                                             GuardrailMetric, StopCondition,
                                             Variant)
from thor_platform.db import get_db_for
from thor_platform.db_bindings import PLATFORM
from thor.intelligence.experiment import service as svc

router = APIRouter(prefix="/v1/experiments", tags=["experiments"])
platform_db = Depends(get_db_for(PLATFORM))
padm = Depends(require_platform_admin)


class VariantIn(BaseModel):
    key: str = Field(min_length=1, max_length=64)
    candidate_id: str | None = None
    is_control: bool = False
    allocation: float = Field(..., gt=0, le=1)
    payload: dict[str, Any] = Field(default_factory=dict)


class GuardrailIn(BaseModel):
    metric_name: str = Field(min_length=1, max_length=128)
    healthy_direction: str = Field(pattern="^(up|down)$")
    max_degradation: float = Field(0, ge=0)
    observation_window: str = "7d"
    enabled: bool = True


class StopConditionIn(BaseModel):
    condition_type: str = Field(min_length=1, max_length=64)
    config: dict[str, Any] = Field(default_factory=dict)
    consecutive_windows: int = Field(1, ge=1)


class ExperimentCreateIn(BaseModel):
    tenant_id: str | None = None
    name: str = Field(min_length=1, max_length=128)
    domain: str = Field(min_length=1, max_length=64)
    env: str = Field(min_length=1, max_length=16)
    unit_type: str | None = None
    playbook_id: str = ""
    candidate_id: str | None = None
    mode: str = "ab"
    variants: list[VariantIn] = Field(..., min_length=2)
    metrics: list[str] = Field(default_factory=list)
    guardrails: list[GuardrailIn] = Field(default_factory=list)
    stop_conditions: list[StopConditionIn] = Field(default_factory=list)
    traffic_policy: dict[str, Any] = Field(default_factory=dict)
    observation_window: str = "7d"


class AssignmentIn(BaseModel):
    tenant_id: str | None = None
    unit_type: str | None = None
    unit_key: str = Field(min_length=1, max_length=255)


class GuardrailEvaluateIn(BaseModel):
    baseline: dict[str, float]
    current: dict[str, float]


def _public(row: Experiment) -> dict[str, Any]:
    return {
        "id": row.id, "tenant_id": row.tenant_id, "name": row.name,
        "domain": row.domain, "env": row.env, "unit_type": row.unit_type,
        "playbook_id": row.playbook_id, "candidate_id": row.candidate_id,
        "mode": row.mode, "status": row.status,
        "traffic_policy": row.traffic_policy or {},
        "metrics": row.metrics or [],
        "observation_window": row.observation_window,
        "result": row.result,
    }


@router.post("", status_code=201)
async def create(req: ExperimentCreateIn, auth: AuthContext = padm,
                 db=platform_db):
    tenant_id = (req.tenant_id or auth.tenant_id or "").strip()
    try:
        row = await svc.create_experiment(
            db, tenant_id=tenant_id, name=req.name, domain=req.domain,
            env=req.env, unit_type=req.unit_type, playbook_id=req.playbook_id,
            candidate_id=req.candidate_id, mode=req.mode,
            variants=[v.model_dump() for v in req.variants], metrics=req.metrics,
            guardrails=[g.model_dump() for g in req.guardrails],
            stop_conditions=[s.model_dump() for s in req.stop_conditions],
            traffic_policy=req.traffic_policy,
            observation_window=req.observation_window, created_by=auth.user_id)
    except svc.ExperimentServiceError as exc:
        raise HTTPException(422, str(exc)) from exc
    await db.commit()
    return _public(row)


@router.get("")
async def list_experiments(tenant_id: str | None = None,
                           env: str | None = None,
                           auth: AuthContext = padm, db=platform_db):
    tenant_id = (tenant_id or auth.tenant_id or "").strip()
    query = select(Experiment).where(Experiment.tenant_id == tenant_id)
    if env:
        query = query.where(Experiment.env == env)
    rows = list((await db.scalars(query.order_by(Experiment.created_at.desc()))).all())
    return {"experiments": [_public(row) for row in rows]}


@router.post("/{experiment_id}/assign")
async def assign(experiment_id: str, req: AssignmentIn,
                 auth: AuthContext = padm, db=platform_db):
    tenant_id = (req.tenant_id or auth.tenant_id or "").strip()
    try:
        row = await svc.assign_unit(db, experiment_id=experiment_id,
                                    tenant_id=tenant_id,
                                    unit_type=req.unit_type,
                                    unit_key=req.unit_key)
    except svc.HoldoutViolation as exc:
        raise HTTPException(409, str(exc)) from exc
    except svc.ExperimentServiceError as exc:
        raise HTTPException(422, str(exc)) from exc
    await db.commit()
    return {"id": row.id, "experiment_id": row.experiment_id,
            "tenant_id": row.tenant_id, "env": row.env,
            "unit_type": row.unit_type, "unit_key": row.unit_key,
            "variant_key": row.variant_key,
            "assignment_hash": row.assignment_hash}


@router.post("/{experiment_id}/guardrails/evaluate")
async def evaluate_guardrails(experiment_id: str, req: GuardrailEvaluateIn,
                              auth: AuthContext = padm, db=platform_db):
    try:
        result = await svc.evaluate_and_maybe_stop(
            db, experiment_id=experiment_id, baseline=req.baseline,
            current=req.current)
    except svc.ExperimentServiceError as exc:
        raise HTTPException(422, str(exc)) from exc
    await db.commit()
    return {"experiment": _public(result.experiment),
            "stopped": result.stopped,
            "rollback_requested": result.rollback_requested,
            "checked": result.verdict.checked,
            "breaches": [b.__dict__ for b in result.verdict.breaches]}


@router.get("/{experiment_id}")
async def get(experiment_id: str, tenant_id: str | None = None,
              auth: AuthContext = padm, db=platform_db):
    row = await db.scalar(select(Experiment).where(
        Experiment.id == experiment_id,
        Experiment.tenant_id == (tenant_id or auth.tenant_id or "")))
    if row is None:
        raise HTTPException(404, "experiment not found")
    variants = list((await db.scalars(select(Variant).where(
        Variant.experiment_id == row.id).order_by(Variant.key))).all())
    guardrails = list((await db.scalars(select(GuardrailMetric).where(
        GuardrailMetric.experiment_id == row.id))).all())
    stops = list((await db.scalars(select(StopCondition).where(
        StopCondition.experiment_id == row.id))).all())
    result = _public(row)
    result["variants"] = [{"key": v.key, "candidate_id": v.candidate_id,
                           "is_control": v.is_control,
                           "allocation": v.allocation, "payload": v.payload}
                          for v in variants]
    result["guardrails"] = [{"metric_name": g.metric_name,
                             "healthy_direction": g.healthy_direction,
                             "max_degradation": g.max_degradation}
                            for g in guardrails]
    result["stop_conditions"] = [{"condition_type": s.condition_type,
                                   "status": s.status, "config": s.config}
                                  for s in stops]
    return result
