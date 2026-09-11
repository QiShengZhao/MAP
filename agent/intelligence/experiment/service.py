"""Experiment Service — the only authority for experiment facts.

3D0/3D1 deliberately keeps policy here rather than in the engine or a domain
pack.  A pack only declares the identity of its assignment unit; this service
owns experiment construction, deterministic assignment, permanent holdout,
Metric Registry references, and guardrail stop/rollback linkage.
"""
from __future__ import annotations

import hashlib
import inspect
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable, Iterable, Mapping

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.domain.intelligence_models import (Assignment, Experiment,
                                             GuardrailMetric, HoldoutMember,
                                             StopCondition, Variant)
from agent.domain.models import now
from agent.domain.optimization_models import OptimizationCandidateRecord
from agent.engine.rsi.guard_metrics import (GuardMetric, GuardVerdict,
                                            evaluate_guard_metrics)
from agent.governance import experiment_repo as repo
from agent.data.analytics.metrics.registry import registry as metric_registry


DEFAULT_UNIT_TYPE = "tenant_playbook"
DEFAULT_HOLDOUT_RATIO = 0.10
VALID_EXPERIMENT_MODES = frozenset({
    "offline", "replay", "simulation", "shadow", "canary", "ab",
    "mab", "progressive_rollout",
})


class ExperimentServiceError(ValueError):
    """Invalid experiment contract or an invalid lifecycle operation."""


class UnknownExperimentUnit(ExperimentServiceError):
    """A pack/unit declaration was not registered with the service."""


class AssignmentError(ExperimentServiceError):
    """Assignment cannot be produced without silently changing policy."""


class HoldoutViolation(AssignmentError):
    """A protected permanent holdout unit was about to be touched."""


class CandidateNotFound(ExperimentServiceError):
    pass


class MetricReferenceError(ExperimentServiceError):
    pass


@dataclass(frozen=True)
class GuardrailStopResult:
    experiment: Experiment
    verdict: GuardVerdict
    stopped: bool
    rollback_requested: bool
    rollback_record: Any = None


# Domain packs register their unit semantics here.  The assignment algorithm
# never interprets a key (site vs tenant×playbook); it only receives an opaque
# declared unit type and stable key.
_DOMAIN_UNITS: dict[str, str] = {}
_BUILTIN_UNITS = frozenset({"tenant_playbook", "site", "tenant", "user"})


def register_domain_pack(pack: Any) -> str:
    """Register a DomainPack's declared assignment unit.

    ``experiment_unit`` is optional for backwards compatibility and defaults
    to tenant×playbook.  Custom declarations are accepted only after this
    explicit registration, making unknown types fail-loud at assignment time.
    """
    unit = getattr(pack, "experiment_unit", None) or DEFAULT_UNIT_TYPE
    if not isinstance(unit, str) or not unit.strip():
        raise UnknownExperimentUnit("domain pack experiment_unit must be non-empty")
    _DOMAIN_UNITS[str(getattr(pack, "name", ""))] = unit.strip()
    return unit.strip()


def declared_unit_type(domain: str) -> str:
    return _DOMAIN_UNITS.get(domain, DEFAULT_UNIT_TYPE)


def _require_unit_type(unit_type: str, *, domain: str | None = None) -> str:
    value = str(unit_type or "").strip()
    if not value:
        raise UnknownExperimentUnit("experiment unit type is required")
    if value not in _BUILTIN_UNITS and value not in _DOMAIN_UNITS.values():
        raise UnknownExperimentUnit(
            f"unknown experiment unit type {value!r}; register a DomainPack "
            "declaration before assigning traffic")
    if domain and domain in _DOMAIN_UNITS and _DOMAIN_UNITS[domain] != value:
        raise UnknownExperimentUnit(
            f"unit type {value!r} does not match domain {domain!r}'s "
            f"declaration {_DOMAIN_UNITS[domain]!r}")
    return value


def _validate_env(env: str) -> str:
    value = str(env or "").strip()
    if not value:
        raise ExperimentServiceError("env is required; sim and prod are physically distinct")
    if value not in {"sim", "prod"}:
        raise ExperimentServiceError(
            f"unsupported experiment env {value!r}; only sim and prod are allowed")
    return value


async def _require_candidate(session: AsyncSession, candidate_id: str,
                             tenant_id: str) -> OptimizationCandidateRecord:
    row = await session.scalar(select(OptimizationCandidateRecord).where(
        OptimizationCandidateRecord.tenant_id == tenant_id,
        (OptimizationCandidateRecord.id == candidate_id)
        | (OptimizationCandidateRecord.candidate_key == candidate_id)))
    if row is None:
        raise CandidateNotFound(
            f"candidate {candidate_id!r} does not exist for tenant {tenant_id!r}")
    return row


async def _require_metric(session: AsyncSession, name: str) -> str:
    metric_name = str(name or "").strip()
    if not metric_name:
        raise MetricReferenceError("metric name is required")
    try:
        row = await metric_registry.require(session, metric_name)
    except Exception as exc:  # registry uses its own stable error hierarchy
        raise MetricReferenceError(
            f"metric {metric_name!r} is not registered/active") from exc
    return row.name


def _normalise_variant(item: Any) -> dict:
    if isinstance(item, Variant):
        return {"key": item.key, "candidate_id": item.candidate_id,
                "is_control": item.is_control, "allocation": item.allocation,
                "payload": item.payload}
    if isinstance(item, Mapping):
        return dict(item)
    raise ExperimentServiceError("variants must be mappings")


def _normalise_guardrail(item: Any) -> dict:
    if isinstance(item, GuardrailMetric):
        return {"metric_name": item.metric_name,
                "healthy_direction": item.healthy_direction,
                "max_degradation": item.max_degradation,
                "observation_window": item.observation_window,
                "enabled": item.enabled}
    if isinstance(item, Mapping):
        return dict(item)
    raise ExperimentServiceError("guardrails must be mappings")


async def create_experiment(
        session: AsyncSession, *, tenant_id: str, name: str, domain: str,
        env: str, variants: Iterable[Mapping[str, Any]],
        metrics: Iterable[str] = (), guardrails: Iterable[Mapping[str, Any]] = (),
        stop_conditions: Iterable[Mapping[str, Any]] = (),
        unit_type: str | None = None, playbook_id: str = "",
        candidate_id: str | None = None, mode: str = "ab",
        traffic_policy: Mapping[str, Any] | None = None,
        observation_window: str = "7d", created_by: str = "") -> Experiment:
    """Construct one complete experiment atomically (without committing).

    References to candidates and metrics are checked before any row is added;
    no malformed experiment can exist waiting for a later runtime failure.
    """
    tenant_id = str(tenant_id or "").strip()
    name = str(name or "").strip()
    domain = str(domain or "").strip()
    if not tenant_id or not name or not domain:
        raise ExperimentServiceError("tenant_id, name and domain are required")
    env = _validate_env(env)
    if mode not in VALID_EXPERIMENT_MODES:
        raise ExperimentServiceError(f"unsupported experiment mode: {mode!r}")
    unit = _require_unit_type(unit_type or declared_unit_type(domain), domain=domain)
    if candidate_id is not None:
        await _require_candidate(session, candidate_id, tenant_id)

    metric_names: list[str] = []
    for metric in metrics:
        metric_names.append(await _require_metric(session, metric))
    policy = dict(traffic_policy or {})
    holdout_ratio = float(policy.get("holdout_ratio", DEFAULT_HOLDOUT_RATIO))
    if not 0 <= holdout_ratio < 1:
        raise ExperimentServiceError("holdout_ratio must be in [0, 1)")

    variants_data = [_normalise_variant(v) for v in variants]
    if len(variants_data) < 2:
        raise ExperimentServiceError("an experiment requires control and variant arms")
    keys = [str(v.get("key", "")).strip() for v in variants_data]
    if any(not key for key in keys) or len(set(keys)) != len(keys):
        raise ExperimentServiceError("variant keys must be non-empty and unique")
    controls = [v for v in variants_data if bool(v.get("is_control", False))]
    if len(controls) != 1:
        raise ExperimentServiceError("exactly one control variant is required")
    allocations = [float(v.get("allocation", 0)) for v in variants_data]
    if any(value <= 0 for value in allocations) or abs(sum(allocations) - 1.0) > 1e-6:
        raise ExperimentServiceError("variant allocations must be positive and sum to 1")

    row = Experiment(tenant_id=tenant_id, name=name, domain=domain, env=env,
                     unit_type=unit, playbook_id=playbook_id or "",
                     candidate_id=candidate_id, mode=mode, status="draft",
                     metrics=list(dict.fromkeys(metric_names)),
                     traffic_policy={**policy, "holdout_ratio": holdout_ratio},
                     observation_window=observation_window or "7d",
                     created_by=created_by or "")
    session.add(row)
    await session.flush()
    for data, key, allocation in zip(variants_data, keys, allocations):
        variant_candidate = data.get("candidate_id")
        if variant_candidate is not None:
            await _require_candidate(session, str(variant_candidate), tenant_id)
        session.add(Variant(
            experiment_id=row.id, key=key, candidate_id=variant_candidate,
            is_control=bool(data.get("is_control", False)), allocation=allocation,
            payload=dict(data.get("payload") or {})))
    # The metric list is a stable experiment contract.  Each entry is only a
    # Metric Registry identity; calculation remains in the registry.
    row.metrics = list(dict.fromkeys(metric_names))
    row.traffic_policy = policy
    for data in guardrails:
        g = _normalise_guardrail(data)
        metric_name = await _require_metric(session, g.get("metric_name", ""))
        direction = str(g.get("healthy_direction", "")).strip()
        if direction not in {"up", "down"}:
            raise ExperimentServiceError("guardrail healthy_direction must be up/down")
        degradation = float(g.get("max_degradation", 0))
        if degradation < 0:
            raise ExperimentServiceError("guardrail max_degradation must be >= 0")
        session.add(GuardrailMetric(
            experiment_id=row.id, metric_name=metric_name,
            healthy_direction=direction, max_degradation=degradation,
            observation_window=str(g.get("observation_window") or observation_window or "7d"),
            enabled=bool(g.get("enabled", True))))
    for data in stop_conditions:
        item = dict(data)
        kind = str(item.get("condition_type", "")).strip()
        if not kind:
            raise ExperimentServiceError("stop condition type is required")
        windows = int(item.get("consecutive_windows", 1))
        if windows < 1:
            raise ExperimentServiceError("consecutive_windows must be >= 1")
        session.add(StopCondition(
            experiment_id=row.id, condition_type=kind,
            config=dict(item.get("config") or {}), consecutive_windows=windows))
    return row


def _hash_bucket(value: str) -> tuple[str, float]:
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
    # Use the first 64 bits for a stable, uniform bucket.
    bucket = int(digest[:16], 16) / float(1 << 64)
    return digest, bucket


async def is_holdout(session: AsyncSession, *, tenant_id: str, env: str,
                     unit_type: str, unit_key: str,
                     ratio: float = DEFAULT_HOLDOUT_RATIO) -> bool:
    env = _validate_env(env)
    unit_type = _require_unit_type(unit_type)
    unit_key = str(unit_key or "").strip()
    if not unit_key:
        raise AssignmentError("unit_key is required")
    member = await repo.get_holdout_member(session, tenant_id=tenant_id,
                                           env=env, unit_type=unit_type,
                                           unit_key=unit_key)
    if member is not None:
        return True
    if not 0 <= ratio < 1:
        raise AssignmentError("holdout ratio must be in [0, 1)")
    _, bucket = _hash_bucket(f"holdout:{tenant_id}:{env}:{unit_type}:{unit_key}")
    if bucket >= ratio:
        return False
    session.add(HoldoutMember(tenant_id=tenant_id, env=env,
                              unit_type=unit_type, unit_key=unit_key,
                              ratio=ratio))
    await session.flush()
    return True


async def assert_not_holdout(session: AsyncSession, *, tenant_id: str,
                             env: str, unit_type: str, unit_key: str,
                             ratio: float = DEFAULT_HOLDOUT_RATIO) -> None:
    if await is_holdout(session, tenant_id=tenant_id, env=env,
                        unit_type=unit_type, unit_key=unit_key, ratio=ratio):
        raise HoldoutViolation(
            f"unit {unit_key!r} is a permanent holdout and cannot be assigned "
            "or applied")


async def assign_unit(session: AsyncSession, *, experiment_id: str,
                      tenant_id: str, unit_key: str,
                      unit_type: str | None = None) -> Assignment:
    """Return an idempotent assignment; permanent holdout always fails loud."""
    experiment = await repo.get_experiment(session, experiment_id,
                                            tenant_id=tenant_id)
    if experiment is None:
        raise AssignmentError("experiment not found for tenant")
    unit = _require_unit_type(unit_type or experiment.unit_type,
                              domain=experiment.domain)
    if unit != experiment.unit_type:
        raise AssignmentError(
            f"assignment unit {unit!r} does not match experiment unit "
            f"{experiment.unit_type!r}")
    unit_key = str(unit_key or "").strip()
    if not unit_key:
        raise AssignmentError("unit_key is required")
    ratio = float((experiment.traffic_policy or {}).get(
        "holdout_ratio", DEFAULT_HOLDOUT_RATIO))
    await assert_not_holdout(session, tenant_id=tenant_id, env=experiment.env,
                             unit_type=unit, unit_key=unit_key, ratio=ratio)
    existing = await repo.get_assignment(session, experiment_id=experiment_id,
                                         tenant_id=tenant_id,
                                         unit_type=unit, unit_key=unit_key)
    if existing is not None:
        return existing
    variants = await repo.get_variants(session, experiment_id)
    if not variants:
        raise AssignmentError("experiment has no variants")
    digest, bucket = _hash_bucket(
        f"assignment:{experiment.id}:{tenant_id}:{unit}:{unit_key}")
    cumulative = 0.0
    selected = variants[-1]
    for variant in variants:
        cumulative += float(variant.allocation)
        if bucket < cumulative:
            selected = variant
            break
    assignment = Assignment(
        experiment_id=experiment.id, tenant_id=tenant_id, env=experiment.env,
        unit_type=unit, unit_key=unit_key, variant_key=selected.key,
        assignment_hash=digest)
    session.add(assignment)
    await session.flush()
    return assignment


async def assert_apply_allowed(session: AsyncSession, *, tenant_id: str,
                               env: str, unit_type: str, unit_key: str) -> None:
    """Shared apply-path guard: no RSI/experiment path may touch holdout."""
    await assert_not_holdout(session, tenant_id=tenant_id, env=env,
                             unit_type=unit_type, unit_key=unit_key)


async def evaluate_and_maybe_stop(
        session: AsyncSession, *, experiment_id: str,
        baseline: Mapping[str, float], current: Mapping[str, float],
        rollback_executor: Callable[..., Any] | None = None,
        apply_result: Any = None, rollback_store: Any = None,
        target_id: str | None = None) -> GuardrailStopResult:
    """Evaluate Registry-backed guardrails and stop/nominate rollback on breach.

    ``evaluate_guard_metrics`` is the sole judgement function.  When the F-24
    executor context is supplied, it is invoked; otherwise the candidate is
    explicitly marked ``rollback_requested`` so an external executor can pick
    it up.  A healthy window leaves the experiment untouched.
    """
    experiment = await repo.get_experiment(session, experiment_id)
    if experiment is None:
        raise ExperimentServiceError(f"experiment not found: {experiment_id!r}")
    rows = await repo.list_guardrails(session, experiment_id)
    if not rows:
        raise ExperimentServiceError("experiment has no enabled guardrails")
    verdict = evaluate_guard_metrics(
        tuple(GuardMetric(signal=row.metric_name,
                           healthy_direction=row.healthy_direction,
                           max_degradation=row.max_degradation) for row in rows),
        baseline=baseline, current=current)
    if not verdict.must_roll_back:
        return GuardrailStopResult(experiment=experiment, verdict=verdict,
                                   stopped=False, rollback_requested=False)
    experiment.status = "stopped"
    experiment.stopped_at = now()
    experiment.result = {
        "status": "stopped",
        "reason": "guardrail_breach",
        "env": experiment.env,
        "breaches": [{"metric": b.signal, "baseline": b.baseline,
                       "current": b.current, "degradation": b.degradation,
                       "allowed": b.allowed} for b in verdict.breaches],
    }
    condition = await repo.get_stop_condition(
        session, experiment_id=experiment_id, condition_type="guardrail_breach")
    if condition is None:
        condition = StopCondition(experiment_id=experiment_id,
                                  condition_type="guardrail_breach")
        session.add(condition)
    condition.status = "triggered"
    condition.triggered_at = now()
    rollback_record = None
    rollback_requested = False
    if rollback_executor is not None:
        result = rollback_executor(
            experiment=experiment, verdict=verdict, apply_result=apply_result,
            store=rollback_store, target_id=target_id or experiment.playbook_id,
            env=experiment.env)
        rollback_record = await result if inspect.isawaitable(result) else result
        rollback_requested = True
    elif experiment.candidate_id:
        candidate = await session.get(OptimizationCandidateRecord,
                                      experiment.candidate_id)
        if candidate is not None:
            candidate.status = "rollback_requested"
            candidate.failure_reason = "experiment guardrail breach"
            rollback_requested = True
    await session.flush()
    return GuardrailStopResult(
        experiment=experiment, verdict=verdict, stopped=True,
        rollback_requested=rollback_requested,
        rollback_record=rollback_record)


async def record_result(session: AsyncSession, *, experiment_id: str,
                        result: Mapping[str, Any], sample_env: str,
                        for_promotion: bool = False,
                        for_sim_promotion: bool = False) -> Experiment:
    """Persist result evidence for either prod promotion or a sim-only gate.

    ``for_promotion`` retains its existing prod-only semantics.  Simulation
    evidence uses a deliberately separate field so it cannot be mistaken for
    production promotion evidence by downstream adapters.
    """
    experiment = await repo.get_experiment(session, experiment_id)
    if experiment is None:
        raise ExperimentServiceError("experiment not found")
    sample_env = _validate_env(sample_env)
    if not isinstance(for_promotion, bool) or not isinstance(for_sim_promotion, bool):
        raise ExperimentServiceError("promotion evidence flags must be boolean")
    if for_promotion and for_sim_promotion:
        raise ExperimentServiceError("promotion evidence kind is ambiguous")
    if for_promotion and (experiment.env != "prod" or sample_env != "prod"):
        raise ExperimentServiceError(
            "experiment conclusions used for promotion must use prod samples")
    if for_sim_promotion and (experiment.env != "sim" or sample_env != "sim"):
        raise ExperimentServiceError(
            "simulation promotion evidence must use sim experiment and samples")
    body = dict(result)
    reserved = {
        "sample_env", "promotion_eligible", "sim_promotion_eligible",
        "promotion_evidence_env",
    }
    if set(body).intersection(reserved):
        raise ExperimentServiceError("promotion evidence fields are authority-owned")
    if for_promotion:
        evidence = {
            **body, "sample_env": sample_env, "promotion_eligible": True,
            "sim_promotion_eligible": False, "promotion_evidence_env": "prod",
        }
    elif for_sim_promotion:
        evidence = {
            **body, "sample_env": sample_env, "promotion_eligible": False,
            "sim_promotion_eligible": True, "promotion_evidence_env": "sim",
        }
    else:
        evidence = {**body, "sample_env": sample_env,
                    "promotion_eligible": False}
    experiment.result = evidence
    experiment.status = "completed" if (for_promotion or for_sim_promotion) else experiment.status
    await session.flush()
    return experiment


class ExperimentService:
    """Small object façade for dependency injection in jobs/API adapters."""

    create = staticmethod(create_experiment)
    assign = staticmethod(assign_unit)
    is_holdout = staticmethod(is_holdout)
    assert_not_holdout = staticmethod(assert_not_holdout)
    assert_apply_allowed = staticmethod(assert_apply_allowed)
    evaluate_and_maybe_stop = staticmethod(evaluate_and_maybe_stop)
    record_result = staticmethod(record_result)
    register_domain_pack = staticmethod(register_domain_pack)
