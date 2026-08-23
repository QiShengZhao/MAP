"""Tool-routing distillation narrow path (3E5-1).

This is an orchestration contract, not a trainer or model-serving
implementation.  Every side effect is injected behind an adapter so tests
and offline jobs can exercise the complete evidence chain without network or
GPU access.
"""
from __future__ import annotations

import hashlib
import inspect
import json
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Mapping, Protocol, Sequence

from agent.intelligence.dataset.factory import DatasetFactory, FactoryResult, RawSample
from agent.intelligence.dataset.types import validate_dataset_payload
from app.domain.training_models import TrainingRequest, TrainingRun


class DistillationError(ValueError):
    """Invalid distillation input or adapter contract."""


class DistillationIntegrationError(RuntimeError):
    """An injected integration adapter failed or returned invalid evidence."""


class DistillationIdempotencyError(DistillationError):
    """A request reuses an idempotency key for a different input."""


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


async def _resolve(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


@dataclass(frozen=True)
class DistillationRequest:
    """One tenant-scoped, versioned tool-routing distillation request."""

    tenant_id: str
    env: str
    version: int
    idempotency_key: str
    tasks: tuple[Mapping[str, Any], ...]
    base_model: str
    dataset_version_id: str
    code_version: str
    seed: int = 0
    baseline_quality: float = 0.0
    baseline_unit_cost: float = 1.0
    training_config: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.tenant_id, str) or not self.tenant_id.strip():
            raise DistillationError("tenant_id is required")
        if self.env not in {"sim", "prod"}:
            raise DistillationError(f"unsupported env: {self.env!r}")
        if not isinstance(self.version, int) or isinstance(self.version, bool) or self.version < 1:
            raise DistillationError("version must be a positive integer")
        for value, field_name in ((self.idempotency_key, "idempotency_key"),
                                  (self.base_model, "base_model"),
                                  (self.dataset_version_id, "dataset_version_id"),
                                  (self.code_version, "code_version")):
            if not isinstance(value, str) or not value.strip():
                raise DistillationError(f"{field_name} is required")
        if not self.tasks or any(not isinstance(task, Mapping) for task in self.tasks):
            raise DistillationError("tasks must be a non-empty mapping sequence")
        for task in self.tasks:
            if task.get("source") == "synthetic" or task.get("synthetic") is True:
                raise DistillationError("shadow tasks must be real, not synthetic")
        for value, field_name in ((self.baseline_quality, "baseline_quality"),
                                  (self.baseline_unit_cost, "baseline_unit_cost")):
            if not isinstance(value, (int, float)) or isinstance(value, bool) or value < 0:
                raise DistillationError(f"{field_name} must be non-negative")
        if self.baseline_unit_cost == 0:
            raise DistillationError("baseline_unit_cost must be positive")
        if not isinstance(self.training_config, Mapping):
            raise DistillationError("training_config must be a mapping")

    @property
    def fingerprint(self) -> str:
        return _digest({
            "tenant_id": self.tenant_id, "env": self.env,
            "version": self.version, "idempotency_key": self.idempotency_key,
            "tasks": list(self.tasks), "base_model": self.base_model,
            "dataset_version_id": self.dataset_version_id,
            "code_version": self.code_version, "seed": self.seed,
            "training_config": dict(self.training_config),
        })


@dataclass(frozen=True)
class TeacherLabel:
    teacher_model: str
    teacher_output: Mapping[str, Any]
    teacher_reasoning: str = ""
    quality_score: float = 0.0
    verification: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.teacher_model.strip() or not isinstance(self.teacher_output, Mapping):
            raise DistillationError("teacher_model and mapping teacher_output are required")
        if not 0 <= self.quality_score <= 1:
            raise DistillationError("teacher quality_score must be between 0 and 1")


@dataclass(frozen=True)
class EvaluationResult:
    quality: float
    unit_cost: float
    metrics: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not 0 <= self.quality <= 1:
            raise DistillationError("evaluation quality must be between 0 and 1")
        if self.unit_cost < 0:
            raise DistillationError("evaluation unit_cost must be non-negative")


@dataclass(frozen=True)
class RegistryRecord:
    model_version_id: str
    model_ref: str
    deployment_id: str = ""


@dataclass(frozen=True)
class ShadowEvidence:
    shadow_run_id: str
    task_count: int
    model_ref: str
    metrics: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class DistillationRunResult:
    status: str
    tenant_id: str
    env: str
    version: int
    idempotency_key: str
    request_fingerprint: str
    dataset_manifest_hash: str
    training_run_id: str
    training_run: TrainingRun | None
    evaluation: EvaluationResult
    model_version_id: str = ""
    deployment_id: str = ""
    shadow: ShadowEvidence | None = None
    evidence: Mapping[str, Any] = field(default_factory=dict)

    @property
    def shadow_allowed(self) -> bool:
        return self.status == "shadowed"


class TeacherAdapter(Protocol):
    def label(self, *, tenant_id: str, env: str, task: Mapping[str, Any],
              seed: int) -> TeacherLabel | Awaitable[TeacherLabel]: ...


class TrainerAdapter(Protocol):
    def submit(self, request: TrainingRequest) -> Any: ...


class EvaluatorAdapter(Protocol):
    def evaluate(self, *, tenant_id: str, env: str, model_ref: str,
                 samples: Sequence[RawSample], seed: int) -> EvaluationResult | Awaitable[EvaluationResult]: ...


class RegistryAdapter(Protocol):
    def register(self, *, tenant_id: str, env: str, version: int,
                 training_run_id: str, base_model: str, submission: Any,
                 idempotency_key: str) -> RegistryRecord | Awaitable[RegistryRecord]: ...

    def deploy_shadow(self, *, tenant_id: str, env: str, version: int,
                      model_version_id: str, training_run_id: str,
                      idempotency_key: str) -> RegistryRecord | Awaitable[RegistryRecord]: ...


class GatewayAdapter(Protocol):
    def shadow(self, *, tenant_id: str, env: str, version: int,
               model_ref: str, tasks: Sequence[Mapping[str, Any]],
               idempotency_key: str) -> ShadowEvidence | Awaitable[ShadowEvidence]: ...


class DistillationPipeline:
    """Execute the complete teacher→dataset→train→eval→shadow path."""

    def __init__(self, *, teacher: TeacherAdapter,
                 trainer: TrainerAdapter, evaluator: EvaluatorAdapter,
                 registry: RegistryAdapter, gateway: GatewayAdapter,
                 dataset_factory: DatasetFactory | Any | None = None):
        self.teacher = teacher
        self.trainer = trainer
        self.evaluator = evaluator
        self.registry = registry
        self.gateway = gateway
        self.dataset_factory = dataset_factory or DatasetFactory()
        self._completed: dict[str, tuple[str, DistillationRunResult]] = {}

    async def run(self, request: DistillationRequest) -> DistillationRunResult:
        prior = self._completed.get(request.idempotency_key)
        if prior is not None:
            prior_fingerprint, result = prior
            if prior_fingerprint != request.fingerprint:
                raise DistillationIdempotencyError(
                    "idempotency_key was already used for a different request")
            return result

        labels: list[TeacherLabel] = []
        samples: list[RawSample] = []
        generation_time = datetime(2026, 1, 1, tzinfo=timezone.utc)
        for index, task in enumerate(request.tasks):
            label = await _resolve(self.teacher.label(
                tenant_id=request.tenant_id, env=request.env, task=task,
                seed=request.seed + index))
            if not isinstance(label, TeacherLabel):
                raise DistillationIntegrationError("teacher must return TeacherLabel")
            labels.append(label)
            payload = {
                "input": dict(task),
                "teacher_output": dict(label.teacher_output),
                "teacher_model": label.teacher_model,
                "teacher_reasoning": label.teacher_reasoning,
                "verification": dict(label.verification),
                "task_type": "tool_routing",
            }
            # ``distillation`` is a registered schema; validate before any
            # factory or adapter side effect.
            validate_dataset_payload("distillation", payload)
            sample_id = f"distill-{_digest((request.fingerprint, index, payload))[:24]}"
            samples.append(RawSample(
                sample_id=sample_id, tenant_id=request.tenant_id, env=request.env,
                source="teacher", consent_scope="own_models", payload=payload,
                quality_score=label.quality_score, label_source="teacher",
                retention="90d", created_at=generation_time))

        dataset = await _resolve(self.dataset_factory.build(
            tenant_id=request.tenant_id, env=request.env,
            dataset_name=f"distillation-{request.idempotency_key}",
            dataset_type="distillation", mode="tenant_training",
            samples=samples))
        manifest_hash = getattr(dataset, "manifest_hash", "")
        if not isinstance(manifest_hash, str) or not manifest_hash:
            raise DistillationIntegrationError("dataset factory returned no manifest hash")

        training_job_id = f"job-{_digest((request.tenant_id, request.env, request.idempotency_key))[:24]}"
        training_run_id = f"run-{_digest((request.fingerprint, manifest_hash))[:24]}"
        training_request = TrainingRequest(
            tenant_id=request.tenant_id, env=request.env,
            base_model=request.base_model,
            dataset_version_id=request.dataset_version_id,
            config={**dict(request.training_config),
                    "dataset_manifest_hash": manifest_hash,
                    "training_job_id": training_job_id},
            seed=request.seed, code_version=request.code_version)
        training_run = TrainingRun(
            id=training_run_id, training_job_id=training_job_id,
            training_config_id=f"config-{_digest(request.training_config)[:24]}",
            tenant_id=request.tenant_id, env=request.env, version=request.version,
            base_model=request.base_model,
            dataset_version_id=request.dataset_version_id, seed=request.seed,
            code_version=request.code_version, status="queued",
            lineage={"dataset_manifest_hash": manifest_hash,
                     "idempotency_key": request.idempotency_key},
        )
        submission = await _resolve(self.trainer.submit(training_request))
        candidate_ref = f"distilled:{request.tenant_id}:{request.env}:{training_run_id}"
        evaluation = await _resolve(self.evaluator.evaluate(
            tenant_id=request.tenant_id, env=request.env, model_ref=candidate_ref,
            samples=samples, seed=request.seed))
        if not isinstance(evaluation, EvaluationResult):
            raise DistillationIntegrationError("evaluator must return EvaluationResult")

        gate_quality = evaluation.quality >= request.baseline_quality
        gate_cost = evaluation.unit_cost <= request.baseline_unit_cost / 10
        common_evidence = {
            "tenant_id": request.tenant_id, "env": request.env,
            "version": request.version, "idempotency_key": request.idempotency_key,
            "request_fingerprint": request.fingerprint,
            "dataset_manifest_hash": manifest_hash,
            "training_run_id": training_run_id,
            "base_model": request.base_model,
            "dataset_version_id": request.dataset_version_id,
            "seed": request.seed, "code_version": request.code_version,
            "quality_gate": gate_quality, "cost_gate": gate_cost,
            "baseline_quality": request.baseline_quality,
            "baseline_unit_cost": request.baseline_unit_cost,
        }
        if not (gate_quality and gate_cost):
            result = DistillationRunResult(
                status="dataset_ready", tenant_id=request.tenant_id,
                env=request.env, version=request.version,
                idempotency_key=request.idempotency_key,
                request_fingerprint=request.fingerprint,
                dataset_manifest_hash=manifest_hash,
                training_run_id=training_run_id, training_run=training_run,
                evaluation=evaluation,
                evidence={**common_evidence, "shadow_blocked": True})
            self._completed[request.idempotency_key] = (request.fingerprint, result)
            return result

        registered = await _resolve(self.registry.register(
            tenant_id=request.tenant_id, env=request.env, version=request.version,
            training_run_id=training_run_id, base_model=request.base_model,
            submission=submission, idempotency_key=request.idempotency_key))
        if not isinstance(registered, RegistryRecord):
            raise DistillationIntegrationError("registry must return RegistryRecord")
        deployed = await _resolve(self.registry.deploy_shadow(
            tenant_id=request.tenant_id, env=request.env, version=request.version,
            model_version_id=registered.model_version_id,
            training_run_id=training_run_id,
            idempotency_key=request.idempotency_key))
        if not isinstance(deployed, RegistryRecord):
            raise DistillationIntegrationError("registry deploy must return RegistryRecord")
        shadow = await _resolve(self.gateway.shadow(
            tenant_id=request.tenant_id, env=request.env, version=request.version,
            model_ref=registered.model_ref, tasks=request.tasks,
            idempotency_key=request.idempotency_key))
        if not isinstance(shadow, ShadowEvidence):
            raise DistillationIntegrationError("gateway must return ShadowEvidence")
        result = DistillationRunResult(
            status="shadowed", tenant_id=request.tenant_id, env=request.env,
            version=request.version, idempotency_key=request.idempotency_key,
            request_fingerprint=request.fingerprint,
            dataset_manifest_hash=manifest_hash, training_run_id=training_run_id,
            training_run=training_run, evaluation=evaluation,
            model_version_id=registered.model_version_id,
            deployment_id=deployed.deployment_id or registered.deployment_id,
            shadow=shadow,
            evidence={**common_evidence, "shadow_blocked": False,
                      "model_version_id": registered.model_version_id,
                      "deployment_id": deployed.deployment_id or registered.deployment_id,
                      "shadow_run_id": shadow.shadow_run_id})
        self._completed[request.idempotency_key] = (request.fingerprint, result)
        return result


__all__ = [
    "DistillationError", "DistillationIdempotencyError",
    "DistillationIntegrationError", "DistillationPipeline",
    "DistillationRequest", "DistillationRunResult", "EvaluationResult",
    "GatewayAdapter", "RegistryAdapter", "RegistryRecord", "ShadowEvidence",
    "TeacherAdapter", "TeacherLabel", "TrainerAdapter",
]
