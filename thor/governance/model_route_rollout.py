"""Governed persistence and rollback for model-router provider weights.

The RSI engine remains domain-free and returns a gated ``OptimizationJob``.
This PLATFORM adapter atomically persists that evidence and creates the one
active route-policy version consumed by ``ModelRouter``.  It never accepts raw
weights without an applied MODEL candidate and an approved gate receipt.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from thor.engine.eval.change_gate import ChangeType
from thor.engine.rsi.levels import SelfImproveLevel
from thor.engine.rsi.optimization_job import JobStatus, OptimizationJob
from thor.domain.model_registry_models import ModelProvider, ModelRoutePolicy
from thor.domain.optimization_models import (
    OptimizationCandidateRecord,
    OptimizationJobRecord,
)
from thor.governance.optimization_repo import candidate_evidence_digest, persist_job


class ModelRouteRolloutError(ValueError):
    """A route candidate cannot safely become serving configuration."""


class ModelRouteRolloutConflict(ModelRouteRolloutError):
    """The active policy changed concurrently; the caller must refresh."""


def _digest(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()


def _normalized_weights(value: Any) -> dict[str, float]:
    if not isinstance(value, Mapping) or not value:
        raise ModelRouteRolloutError("route weights must be a non-empty mapping")
    weights: dict[str, float] = {}
    for raw_name, raw_weight in value.items():
        name = str(raw_name).strip()
        if not name:
            raise ModelRouteRolloutError("route provider name must be non-empty")
        if isinstance(raw_weight, bool):
            raise ModelRouteRolloutError(
                f"route weight for provider {name!r} must be numeric")
        try:
            weight = float(raw_weight)
        except (TypeError, ValueError) as exc:
            raise ModelRouteRolloutError(
                f"route weight for provider {name!r} must be numeric") from exc
        if not math.isfinite(weight) or weight < 0:
            raise ModelRouteRolloutError(
                f"route weight for provider {name!r} must be finite and non-negative")
        weights[name] = weight
    total = sum(weights.values())
    if total <= 0:
        raise ModelRouteRolloutError("route weights must contain a positive value")
    return {name: weight / total for name, weight in sorted(weights.items())}


def _applied_candidate(job: OptimizationJob, candidate_id: str | None):
    if job.status is not JobStatus.CLOSED:
        raise ModelRouteRolloutError("route OptimizationJob must be closed")
    applied = [
        candidate for candidate in job.candidates
        if job.applied_record(candidate.candidate_id) is not None
    ]
    if candidate_id is not None:
        applied = [candidate for candidate in applied
                   if candidate.candidate_id == candidate_id]
    if len(applied) != 1:
        raise ModelRouteRolloutError(
            "route rollout requires exactly one applied candidate")
    candidate = applied[0]
    receipt = job.applied_record(candidate.candidate_id)
    digest = candidate_evidence_digest(
        change_type=candidate.descriptor.change_type.value,
        rsi_level=candidate.descriptor.rsi_level.value,
        target=candidate.descriptor.target,
        params=dict(candidate.params),
        payload=dict(candidate.payload),
    )
    if candidate.descriptor.change_type is not ChangeType.MODEL:
        raise ModelRouteRolloutError("route rollout requires a MODEL candidate")
    if receipt is None or not receipt.gate_report.approved:
        raise ModelRouteRolloutError("route rollout requires an approved gate receipt")
    if receipt.confirmation is None:
        raise ModelRouteRolloutError(
            "serving route rollout requires human confirmation audit")
    encoded = candidate.params.get("route_weights")
    try:
        params_weights = json.loads(encoded) if isinstance(encoded, str) else None
    except json.JSONDecodeError as exc:
        raise ModelRouteRolloutError("candidate route_weights params are malformed") from exc
    payload_weights = _normalized_weights(candidate.payload.get("weights"))
    if _normalized_weights(params_weights) != payload_weights:
        raise ModelRouteRolloutError(
            "candidate params and payload route weights do not match")
    return candidate, payload_weights


async def apply_gated_route_job(
    session: AsyncSession,
    job: OptimizationJob,
    *,
    tenant_id: str,
    env: str,
    candidate_id: str | None = None,
    created_by: str = "rsi:model-router-optimizer",
) -> ModelRoutePolicy:
    """Persist a gated job and activate one immutable policy version."""
    if not tenant_id.strip() or not env.strip():
        raise ModelRouteRolloutError("tenant_id and env are required")
    candidate, weights = _applied_candidate(job, candidate_id)
    receipt = job.applied_record(candidate.candidate_id)
    digest = candidate_evidence_digest(
        change_type=candidate.descriptor.change_type.value,
        rsi_level=candidate.descriptor.rsi_level.value,
        target=candidate.descriptor.target,
        params=dict(candidate.params),
        payload=dict(candidate.payload),
    )
    return await _activate_policy(
        session,
        tenant_id=tenant_id,
        env=env,
        target=candidate.descriptor.target,
        weights=weights,
        source_job_id=job.job_id,
        source_candidate_key=candidate.candidate_id,
        gate_reason=receipt.gate_report.reason,
        objective=candidate.payload.get("objective"),
        candidate_digest=digest,
        created_by=created_by,
        job_to_persist=job,
    )


async def apply_persisted_route_candidate(
    session: AsyncSession,
    *,
    tenant_id: str,
    env: str,
    job_id: str,
    candidate_key: str,
    created_by: str,
) -> ModelRoutePolicy:
    """Activate an already persisted, fully audited MODEL candidate.

    This is the operator/worker continuation path.  It accepts no client
    supplied weights; both the route and its weights are reconstructed from
    the immutable OptimizationJob evidence.
    """
    if not all(value.strip() for value in (
            tenant_id, env, job_id, candidate_key, created_by)):
        raise ModelRouteRolloutError(
            "persisted rollout requires tenant, env, job, candidate and actor")
    job = await session.get(OptimizationJobRecord, job_id)
    candidate = await session.scalar(select(OptimizationCandidateRecord).where(
        OptimizationCandidateRecord.tenant_id == tenant_id,
        OptimizationCandidateRecord.job_id == job_id,
        OptimizationCandidateRecord.candidate_key == candidate_key,
    ))
    if (job is None or job.tenant_id != tenant_id or job.status != "closed"
            or job.kind != "l_a_model_route"):
        raise ModelRouteRolloutError(
            "persisted route OptimizationJob is missing, foreign or not closed")
    if candidate is None:
        raise ModelRouteRolloutError("persisted route candidate was not found")
    audit = candidate.apply_audit if isinstance(candidate.apply_audit, dict) else {}
    gate = audit.get("gate") if isinstance(audit.get("gate"), dict) else {}
    confirmation = (audit.get("human_confirmation")
                    if isinstance(audit.get("human_confirmation"), dict) else {})
    if (candidate.change_type != ChangeType.MODEL.value
            or candidate.rsi_level != SelfImproveLevel.L_A.value
            or candidate.status != "evaluated" or not candidate.applied
            or not gate.get("approved")
            or gate.get("change_type") != ChangeType.MODEL.value
            or gate.get("target") != candidate.target
            or gate.get("rsi_level") != SelfImproveLevel.L_A.value
            or not all(str(value or "").strip() for value in (
                candidate.human_confirmed_by,
                candidate.human_confirmed_at,
                candidate.human_confirmed_role,
                confirmation.get("confirmed_by"),
                confirmation.get("confirmed_at"),
                confirmation.get("actor_role"),
            ))
            or confirmation.get("confirmed_by") != candidate.human_confirmed_by
            or confirmation.get("confirmed_at") != candidate.human_confirmed_at
            or confirmation.get("actor_role") != candidate.human_confirmed_role):
        raise ModelRouteRolloutError(
            "persisted route candidate lacks applied MODEL gate/confirmation audit")
    digest = candidate_evidence_digest(
        change_type=candidate.change_type,
        rsi_level=candidate.rsi_level,
        target=candidate.target,
        params=dict(candidate.params or {}),
        payload=dict(candidate.payload or {}),
    )
    if audit.get("candidate_digest") != digest:
        raise ModelRouteRolloutError(
            "persisted route candidate changed after gate approval")
    encoded = (candidate.params or {}).get("route_weights")
    try:
        params_weights = json.loads(encoded) if isinstance(encoded, str) else None
    except json.JSONDecodeError as exc:
        raise ModelRouteRolloutError(
            "persisted candidate route_weights params are malformed") from exc
    weights = _normalized_weights((candidate.payload or {}).get("weights"))
    if _normalized_weights(params_weights) != weights:
        raise ModelRouteRolloutError(
            "persisted candidate params and payload route weights do not match")
    return await _activate_policy(
        session,
        tenant_id=tenant_id,
        env=env,
        target=candidate.target,
        weights=weights,
        source_job_id=job_id,
        source_candidate_key=candidate_key,
        gate_reason=str(gate.get("reason") or "approved"),
        objective=(candidate.payload or {}).get("objective"),
        candidate_digest=digest,
        created_by=created_by,
    )


async def _activate_policy(
    session: AsyncSession,
    *,
    tenant_id: str,
    env: str,
    target: str,
    weights: dict[str, float],
    source_job_id: str,
    source_candidate_key: str,
    gate_reason: str,
    objective: Any,
    candidate_digest: str,
    created_by: str,
    job_to_persist: OptimizationJob | None = None,
) -> ModelRoutePolicy:
    idempotency_key = _digest("apply", source_job_id, source_candidate_key)

    existing = await session.scalar(select(ModelRoutePolicy).where(
        ModelRoutePolicy.tenant_id == tenant_id,
        ModelRoutePolicy.env == env,
        ModelRoutePolicy.idempotency_key == idempotency_key,
    ))
    if existing is not None:
        if (existing.target != target or existing.weights != weights
                or existing.source_job_id != source_job_id
                or existing.source_candidate_key != source_candidate_key
                or (existing.lineage or {}).get("candidate_digest")
                != candidate_digest):
            raise ModelRouteRolloutError("route rollout idempotency conflict")
        return existing

    provider_names = set((await session.scalars(select(ModelProvider.name).where(
        ModelProvider.tenant_id == tenant_id,
        ModelProvider.env == env,
        ModelProvider.status == "active",
    ))).all())
    unknown = set(weights) - provider_names
    if unknown:
        raise ModelRouteRolloutError(
            f"route policy references inactive or unknown provider(s): {sorted(unknown)}")

    active = await session.scalar(select(ModelRoutePolicy).where(
        ModelRoutePolicy.tenant_id == tenant_id,
        ModelRoutePolicy.env == env,
        ModelRoutePolicy.target == target,
        ModelRoutePolicy.status == "active",
    ).with_for_update())
    if active is not None and active.weights == weights:
        raise ModelRouteRolloutConflict(
            "route candidate is identical to the active policy")
    max_version = await session.scalar(select(func.max(ModelRoutePolicy.version)).where(
        ModelRoutePolicy.tenant_id == tenant_id,
        ModelRoutePolicy.env == env,
        ModelRoutePolicy.target == target,
    )) or 0

    if job_to_persist is not None:
        await persist_job(
            session, job_to_persist, tenant_id=tenant_id, commit=False)
    if active is not None:
        active.status = "superseded"
    row = ModelRoutePolicy(
        tenant_id=tenant_id,
        env=env,
        target=target,
        version=max_version + 1,
        status="active",
        operation="apply",
        weights=weights,
        idempotency_key=idempotency_key,
        source_job_id=source_job_id,
        source_candidate_key=source_candidate_key,
        previous_policy_id=active.id if active is not None else None,
        lineage={
            "gate_reason": gate_reason,
            "objective": objective,
            "candidate_digest": candidate_digest,
        },
        created_by=created_by,
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        replay = await session.scalar(select(ModelRoutePolicy).where(
            ModelRoutePolicy.tenant_id == tenant_id,
            ModelRoutePolicy.env == env,
            ModelRoutePolicy.idempotency_key == idempotency_key,
        ))
        if (replay is not None and replay.target == target
                and replay.weights == weights
                and replay.source_job_id == source_job_id
                and replay.source_candidate_key == source_candidate_key
                and (replay.lineage or {}).get("candidate_digest")
                == candidate_digest):
            return replay
        raise ModelRouteRolloutConflict(
            "concurrent model route update; refresh active policy and retry") from exc
    return row


async def rollback_route_policy(
    session: AsyncSession,
    *,
    tenant_id: str,
    env: str,
    target: str,
    expected_active_policy_id: str,
    idempotency_key: str,
    actor: str,
    reason: str,
) -> ModelRoutePolicy:
    """Create a new active version restoring the immediately previous weights."""
    if not all(value.strip() for value in (
            tenant_id, env, target, expected_active_policy_id,
            idempotency_key, actor, reason)):
        raise ModelRouteRolloutError(
            "rollback requires scope, expected policy, idempotency, actor and reason")
    key = _digest("rollback", tenant_id, env, target, idempotency_key)
    replay = await session.scalar(select(ModelRoutePolicy).where(
        ModelRoutePolicy.tenant_id == tenant_id,
        ModelRoutePolicy.env == env,
        ModelRoutePolicy.idempotency_key == key,
    ))
    if replay is not None:
        return replay

    active = await session.scalar(select(ModelRoutePolicy).where(
        ModelRoutePolicy.tenant_id == tenant_id,
        ModelRoutePolicy.env == env,
        ModelRoutePolicy.target == target,
        ModelRoutePolicy.status == "active",
    ).with_for_update())
    if active is None or active.id != expected_active_policy_id:
        raise ModelRouteRolloutConflict(
            "active route policy changed; refusing stale rollback")
    if active.previous_policy_id is None:
        raise ModelRouteRolloutError("active route policy has no previous version")
    previous = await session.get(ModelRoutePolicy, active.previous_policy_id)
    if previous is None or previous.tenant_id != tenant_id or previous.env != env:
        raise ModelRouteRolloutError("previous route policy is unavailable")

    active.status = "superseded"
    row = ModelRoutePolicy(
        tenant_id=tenant_id,
        env=env,
        target=target,
        version=active.version + 1,
        status="active",
        operation="rollback",
        weights=dict(previous.weights),
        idempotency_key=key,
        previous_policy_id=active.id,
        lineage={
            "rollback_of_policy_id": active.id,
            "restored_policy_id": previous.id,
            "reason": reason,
        },
        created_by=actor,
    )
    session.add(row)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        replay = await session.scalar(select(ModelRoutePolicy).where(
            ModelRoutePolicy.tenant_id == tenant_id,
            ModelRoutePolicy.env == env,
            ModelRoutePolicy.idempotency_key == key,
        ))
        if replay is not None:
            return replay
        raise ModelRouteRolloutConflict(
            "concurrent model route rollback; refresh active policy and retry") from exc
    return row
